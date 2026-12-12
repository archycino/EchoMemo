import { test, expect } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { panelTest } from "./panel-test.mjs";

test.use({
  channel: process.env.ECHO_BROWSER || "chrome",
  viewport: { width: 1280, height: 900 },
});
test("review one round, protect later edits and review Git in place", async ({
  page,
}, info) => {
  test.setTimeout(120000);
  const home = mkdtempSync(join(tmpdir(), "echo-review-"));
  const { python, env, url, start, close } = await panelTest(home);
  try {
    const cfg = join(home, "demo", "north", "config.toml");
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
    const files = JSON.parse(
      execFileSync(
        python,
        [
          "-c",
          `
import json,sys
from echomemo.config import load_config
from echomemo.modules import load_modules
from echomemo.service import EchoMemoService
c=load_config(sys.argv[1])
paths=[]
with EchoMemoService(c,load_modules(c)) as s:
 for key,title,body,extra,why in [("E21","北馆领取通知","周四到侧门。","带纸质凭证。","补充领取要求"),("E31","院中玉兰","四月初开花。","核对日记后订正为三月末。","订正玉兰花期")]:
  n=s.memory_write("create",node_id=key,title=title,summary=title,keywords=[title],content=body)
  s.invoke("memory_write",dict(mode="append",node_id=key,expected_hash=n["content_hash"],content=extra,change=dict(round_id="上午整理",item_id=key,reason=why,evidence=[key])))
  paths.append(str(s.writer.root/n["rel_path"]))
print(json.dumps(paths))
`,
          cfg,
        ],
        { env, encoding: "utf8" },
      ),
    );
    const later = readFileSync(files[0], "utf8") + "\n代领还需委托书。\n";
    writeFileSync(files[0], later);
    await start(cfg);
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await page.goto(url);
    const b = (name) => page.getByRole("button", { name, exact: true });
    page.setDefaultTimeout(10000);
    await b("整理").click();
    await b("变更审查").click();
    const row = page
      .locator(".reviewItem>button")
      .filter({ hasText: "补充领取要求" });
    const unread = row.getByText("未审阅", { exact: true });
    await expect(unread).toHaveCSS("background-color", "rgb(191, 82, 89)");
    await expect(unread).toHaveCSS("color", "rgb(255, 255, 255)");
    await row.click();
    await b("标为已审阅").click();
    await expect(row).toContainText("已审阅");
    await expect(unread).toHaveCount(0);
    await expect(row).toHaveAttribute("aria-expanded", "true");
    await page.getByLabel("搜索变更").fill("北馆");
    await b("预览整轮撤回").click();
    const dialog = page.getByRole("dialog", { name: "撤回预览" });
    await expect(dialog).toContainText("订正玉兰花期");
    await expect(dialog).toContainText("保留");
    await page.screenshot({ path: info.outputPath("undo.png") });
    await b("确认撤回并更新 1 篇").click();
    await expect(dialog).toHaveCount(0);
    expect(readFileSync(files[0], "utf8")).toBe(later);
    expect(readFileSync(files[1], "utf8")).not.toContain("三月末");
    await page.getByLabel("搜索变更").fill("");
    await expect(
      page
        .locator(".reviewItem>button")
        .filter({ hasText: "订正玉兰花期" })
        .first(),
    ).toContainText("已撤回");
    await page.getByLabel("搜索变更").blur();
    await page.screenshot({ path: info.outputPath("review.png") });
    execFileSync("git", ["init", "-q", join(home, "demo", "north", "Memory")]);
    await b("刷新").click();
    const git = page.locator(".fileChange").filter({ hasText: "北馆领取通知" });
    await git.locator("button").first().click();
    let submitted = 0,
      release;
    const blocked = new Promise((resolve) => {
      release = resolve;
    });
    const markRoute = async (route) => {
      if (route.request().postDataJSON().action !== "git_mark")
        return route.continue();
      submitted += 1;
      if (submitted > 1) return route.continue();
      await blocked;
      await route.fulfill({
        status: 422,
        json: { message: "演示标记暂时失败" },
      });
    };
    await page.route("**/panel/changes", markRoute);
    const mark = git.getByRole("button", { name: "标为已审阅", exact: true });
    await mark.click();
    await expect(mark).toBeDisabled();
    await mark.evaluate((button) => button.click());
    await expect.poll(() => submitted).toBe(1);
    release();
    await expect(git.getByRole("alert")).toContainText("演示标记暂时失败");
    await expect(mark).toBeEnabled();
    expect(submitted).toBe(1);
    await mark.click();
    await expect(git.getByText("取消已审阅")).toBeVisible();
    expect(submitted).toBe(2);
    writeFileSync(files[0], later + "又有补充。");
    await b("刷新").click();
    await git.locator("button").first().click();
    await expect(git.getByText("标为已审阅")).toBeVisible();
    expect(errors).toEqual([]);
  } finally {
    await close();
  }
});
