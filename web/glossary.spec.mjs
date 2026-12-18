import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { panelTest } from "./panel-test.mjs";

test.use({
  channel: process.env.ECHO_BROWSER || "chrome",
  viewport: { width: 1280, height: 800 },
});

test("keyword chips control wake selection without removing search or changing untouched notes", async ({
  page,
}, info) => {
  test.setTimeout(120000);
  const home = mkdtempSync(join(tmpdir(), "echo-glossary-"));
  const { python, env, url, start, close } = await panelTest(home);
  try {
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
    const root = join(home, "demo", "north", "Memory", "02_Notes");
    mkdirSync(root, { recursive: true });
    const path = join(root, "legacy.md");
    writeFileSync(
      path,
      `---
id: legacy
title: 旧航线
summary: 巡查记录
keywords: ["东岸,西岸，灯塔、北梯", "夜巡"]
glossary_terms: ["雾礁 Ａ７"]
---
沿着堤坝向北走。
`,
    );
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await start(join(home, "demo", "north", "config.toml"));
    await page.goto(url);
    const button = (name) => page.getByRole("button", { name, exact: true });
    const input = page.getByRole("textbox", { name: "关键词", exact: true });
    const tags = page.locator(".wordName");
    const reading = page.getByLabel("关键词", { exact: true }).locator("span");
    const toggle = (word) => button("唤醒时展示 " + word);
    const rename = async (from, to) => {
      await toggle(from).dblclick();
      const field = page.getByLabel("重命名 " + from, { exact: true });
      await field.fill(to);
      await field.press("Enter");
    };
    const search = page.getByLabel("搜索本库记忆");
    const nav = page.getByRole("navigation", { name: "记忆目录" });
    const open = async (q, title) => {
      await search.fill(q);
      await nav.getByRole("button", { name: new RegExp(title) }).click();
      await expect(page.locator("main h1")).toHaveText(title);
    };
    const legacyName = "东岸,西岸，灯塔、北梯";
    await open("礁 a7", "旧航线");
    await expect(reading).toHaveText(["#" + legacyName, "#夜巡", "#雾礁 Ａ７"]);
    await expect(page.locator(".wakeWord")).toHaveText("#雾礁 Ａ７");
    await button("编辑").click();
    await expect(tags).toHaveText([legacyName, "夜巡", "雾礁 Ａ７"]);
    await toggle("雾礁 Ａ７").click();
    await toggle("雾礁 Ａ７").click();
    await expect(button("保存")).toBeDisabled();
    await page.getByLabel("摘要", { exact: true }).fill("沿海巡逻");
    const request = page.waitForRequest("**/panel/save");
    await button("保存").click();
    expect((await request).postDataJSON().changes).toEqual({
      summary: "沿海巡逻",
    });
    await expect(page.locator("main h1")).toHaveText("旧航线");
    expect(
      readFileSync(path, "utf8").split("glossary_terms:")[0],
    ).not.toContain("雾礁");
    await button("编辑").click();
    await toggle("雾礁 Ａ７").click();
    const edit = page.waitForRequest("**/panel/save");
    await button("保存").click();
    expect((await edit).postDataJSON().changes).toEqual({
      keywords: [legacyName, "夜巡", "雾礁 Ａ７"],
      glossary_terms: [],
    });
    await expect(reading).toHaveText(["#" + legacyName, "#夜巡", "#雾礁 Ａ７"]);
    await expect(page.locator(".wakeWord")).toHaveCount(0);
    await page.reload();
    await open("礁 a7", "旧航线");
    await expect(reading).toHaveText(["#" + legacyName, "#夜巡", "#雾礁 Ａ７"]);

    await button("新建记忆").click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("标题", { exact: true }).fill("深夜巡查");
    await dialog.getByLabel("摘要").fill("巡查时的见闻");
    await dialog.getByLabel("正文", { exact: true }).fill("沿着堤坝向北走。");
    await input.fill("夜巡,月湾，海岸、航灯,月湾");
    await input.press("Enter");
    await expect(tags).toHaveText(["夜巡", "月湾", "海岸", "航灯"]);
    await expect(toggle("月湾")).toHaveAttribute("aria-pressed", "false");
    await toggle("月湾").click();
    await input.fill("白帆");
    await button("创建并打开").click();
    await expect(page.locator("main h1")).toHaveText("深夜巡查");
    await expect(reading).toHaveText([
      "#夜巡",
      "#月湾",
      "#海岸",
      "#航灯",
      "#白帆",
    ]);
    await expect(page.locator(".wakeWord")).toHaveText("#月湾");
    await search.fill("");
    await expect(nav).toContainText("深夜巡查");
    await page.screenshot({ path: info.outputPath("keywords.png") });

    await button("编辑").click();
    await rename("月湾", "海湾");
    await expect(toggle("海湾")).toHaveAttribute("aria-pressed", "true");
    await rename("海湾", "海岸");
    await expect(tags).toHaveText(["夜巡", "海岸", "航灯", "白帆"]);
    await expect(toggle("海岸")).toHaveAttribute("aria-pressed", "true");
    await rename("航灯", "红,绿灯");
    await expect(toggle("红,绿灯")).toHaveAttribute("aria-pressed", "false");
    await expect(page.locator(".wordName svg")).toHaveCount(0);
    await input.fill("观测站,A7,Ａ７,东岸,渔船,潮汐,白鹭,港口");
    await input.press("Enter");
    await expect(tags).toHaveCount(11);
    const rowCount = await tags.evaluateAll(
      (items) =>
        new Set(
          items.map((item) => Math.round(item.getBoundingClientRect().top)),
        ).size,
    );
    expect(rowCount).toBeLessThanOrEqual(2);
    await page.screenshot({ path: info.outputPath("keywords-editor.png") });
    await input.fill("礁石");
    await page.keyboard.press("Control+s");
    await expect(reading).toHaveCount(12);
    await expect(reading).toContainText(["#红,绿灯", "#礁石"]);
    await expect(page.locator(".wakeWord")).toHaveText("#海岸");
    await button("编辑").click();
    await rename("海岸", "北堤");
    await button("保存").click();
    await expect(page.locator(".wakeWord")).toHaveText("#北堤");
    await button("召回").click();
    await button("唤醒设置").click();
    await expect(page.locator("#wake-glossary")).toContainText("北堤");
    await expect(page.locator("#wake-glossary")).not.toContainText("礁石");
    await button("整理").click();
    await button("变更审查").click();
    const latest = page
      .locator(".reviewItem>button")
      .filter({ hasText: "深夜巡查" })
      .first();
    if ((await latest.getAttribute("aria-expanded")) !== "true")
      await latest.click();
    await expect(page.locator(".reviewKeywordHint").first()).toContainText(
      "唤醒关键词",
    );
    await button("预览撤回此项").first().click();
    await expect(dialog).toContainText("唤醒关键词");
    await page.screenshot({ path: info.outputPath("keyword-undo.png") });
    await button("确认撤回并更新 1 篇").click();
    await expect(dialog).toHaveCount(0);
    await button("阅读").click();
    await open("深夜巡查", "深夜巡查");
    await expect(page.locator(".wakeWord")).toHaveText("#海岸");
    await button("编辑").click();
    await button("移除关键词 海岸").click();
    await toggle("红,绿灯").press("F2");
    await page.getByLabel("重命名 红,绿灯", { exact: true }).press("Escape");
    await input.fill("最后一个词");
    await button("保存").click();
    await expect(reading).toContainText(["#最后一个词"]);
    await expect(page.locator(".wakeWord")).toHaveCount(0);
    await button("编辑").click();
    const remove = page.getByRole("button", { name: /^移除关键词 / });
    while (await remove.count()) await remove.first().click();
    await button("保存").click();
    await expect(
      page.getByText("请至少填写一个关键词。", { exact: true }),
    ).toBeVisible();
    expect(errors).toEqual([]);
  } finally {
    await close();
  }
});
