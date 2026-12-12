import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { once } from "node:events";
import { mkdtempSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { panelTest } from "./panel-test.mjs";

test.use({ channel: process.env.ECHO_BROWSER || "chrome" });

test("read back a lost grant response without repeating the save", async ({
  page,
}, info) => {
  test.setTimeout(60000);
  const home = mkdtempSync(join(tmpdir(), "echo-vectors-"));
  const { python, env, url, start, close } = await panelTest(home);
  let offline = true;
  const provider = createServer(async (request, response) => {
    let body = "";
    request.setEncoding("utf8");
    for await (const part of request) body += part;
    const { input } = JSON.parse(body);
    if (offline && input[0] !== "The library opens in spring.") {
      response.writeHead(503).end();
      return;
    }
    const data = input.map((_, index) => ({ index, embedding: [1, 0] }));
    response.end(JSON.stringify({ data }));
  }).listen(0, "127.0.0.1");
  try {
    await once(provider, "listening");
    execFileSync(
      python,
      [
        "-m",
        "echomemo.cli",
        "init",
        "--home",
        home,
        "--env",
        "demo",
        "--profile",
        "north",
        "--sample",
        "north",
      ],
      { env },
    );
    await start(join(home, "demo", "north", "config.toml"));
    await page.goto(url);
    const button = (name) => page.getByRole("button", { name, exact: true });
    await button("召回").click();
    await button("召回设置").click();
    const panel = page.getByRole("region", { name: "召回设置" });
    const status = panel.locator(".vectorSection .panelPill");
    await expect(status).toHaveText("未启用", { timeout: 15000 });
    await panel.getByText("配置向量接口", { exact: true }).click();
    await panel
      .getByLabel("完整接口地址")
      .fill(`http://127.0.0.1:${provider.address().port}/embed`);
    await panel.getByLabel("模型名称").fill("sample");
    await panel.getByRole("checkbox").check();
    const actions = [];
    await page.route("**/panel/recall-settings/save", async (route) => {
      const { action } = route.request().postDataJSON();
      actions.push(action);
      if (action === "rebuild") return route.continue();
      const response = await route.fetch();
      expect(response.ok()).toBe(true);
      await route.abort();
    });
    await button("保存并启用向量").click();
    await expect(status).toHaveText("已启用 · 索引需检查");
    await expect(panel).toContainText("HTTP 503");
    await expect(panel).toContainText("后台仍可发送记忆更新");
    await page.screenshot({ path: info.outputPath("enabled.png") });
    offline = false;
    await button("重建当前索引").click();
    await expect(status).toHaveText("已启用");
    await button("关闭并清除密钥和缓存").click();
    await page.route("**/panel/recall-settings", (route) => route.abort(), {
      times: 1,
    });
    await button("确认关闭并清除").click();
    await expect(panel).toContainText("暂时无法确认向量是否已启用");
    await expect(status).toHaveCount(0);
    await panel.getByRole("button", { name: "重试" }).click();
    await expect(status).toHaveText("已关闭");
    expect(actions).toEqual(["enable", "rebuild", "disable"]);
  } finally {
    provider.close();
    await close();
  }
});
