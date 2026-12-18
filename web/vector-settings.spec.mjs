import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { once } from "node:events";
import { mkdtempSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { panelTest } from "./panel-test.mjs";

test.use({ channel: process.env.ECHO_BROWSER || "chrome" });

test("read back a lost grant response without repeating the save", async ({
  page,
}, info) => {
  test.setTimeout(90000);
  const home = mkdtempSync(join(tmpdir(), "echo-vectors-"));
  const { python, env, url, start, close } = await panelTest(home);
  let offline = true;
  let validation, lateSave;
  const provider = createServer(async (request, response) => {
    let body = "";
    request.setEncoding("utf8");
    for await (const part of request) body += part;
    const { input } = JSON.parse(body);
    if (validation && input[0] === "The library opens in spring.") {
      validation.started.resolve();
      await validation.resume.promise;
    }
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
    const role = join(home, "demo", "north");
    for (const id of ["dawn", "dusk"]) {
      writeFileSync(
        join(role, "Memory", "03_Journal", id + ".md"),
        `---\nid: ${id}\ntitle: ${id}\ntopics: [demo_core, tide]\n---\n观测潮汐。`,
      );
    }
    await start(join(role, "config.toml"));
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
      if (validation && action === "enable") {
        lateSave = route.fetch();
        await validation.started.promise;
        return route.abort();
      }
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
    await button("召回测试").click();
    const lab = page.getByRole("region", { name: "召回测试" });
    await lab.getByLabel("查找方式").selectOption("vector");
    await lab.getByLabel("查询词").fill("潮汐");
    await lab.getByText("更多条件", { exact: true }).click();
    await lab.getByText("高级诊断条件", { exact: true }).click();
    await lab.getByLabel("每页条数").fill("1");
    await button("运行召回").click();
    const pages = lab.locator(".panelPagination");
    await pages.getByRole("button", { name: "下一页" }).click();
    await expect(pages).toContainText("第 2 页");
    const middle = await lab.locator(".hit b").first().textContent();
    await pages.getByRole("button", { name: "下一页" }).click();
    await expect(pages).toContainText("第 3 页");
    await expect(pages.getByRole("button", { name: "下一页" })).toBeDisabled();
    await pages.getByRole("button", { name: "上一页" }).click();
    await expect(pages).toContainText("第 2 页");
    await expect(lab.locator(".hit b").first()).toHaveText(middle);
    // Only the real topic has a document to open.
    await lab.getByLabel("查找方式").selectOption("keyword");
    await button("运行召回").click();
    await lab.getByText(/关联主题 · 2/).click();
    await expect(lab.getByText("待补建主题")).toBeVisible();
    await expect(button("阅读「tide」")).toHaveCount(0);
    await expect(button("阅读「交接备忘」")).toBeVisible();
    await button("召回设置").click();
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
    // Disconnect during validation. An immediate read still returns the old,
    // disabled revision, although the original save can commit afterwards.
    validation = {
      started: Promise.withResolvers(),
      resume: Promise.withResolvers(),
    };
    await panel.getByText("配置向量接口", { exact: true }).click();
    await panel.getByRole("checkbox").check();
    await button("保存并启用向量").click();
    await expect(panel).toContainText("暂时无法确认向量是否已启用");
    await expect(status).toHaveCount(0);
    validation.resume.resolve();
    expect((await lateSave).ok()).toBe(true);
    await panel.getByRole("button", { name: "重试" }).click();
    await expect(status).toHaveText("已启用");
    expect(actions).toEqual(["enable", "rebuild", "disable", "enable"]);
  } finally {
    validation?.resume.resolve();
    await lateSave?.catch(() => {});
    provider.close();
    await close();
  }
});
