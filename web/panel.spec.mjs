import { test, expect } from "@playwright/test";
import { spawn, execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync, readdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { panelTest } from "./panel-test.mjs";
import { once } from "node:events";
import { createInterface } from "node:readline";
test.use({
  channel: process.env.ECHO_BROWSER || "chrome",
  viewport: { width: 1440, height: 900 },
});
test("offline workbench, role isolation, external edits and desktop split view", async ({
  page,
  browser,
}, info) => {
  test.setTimeout(150000);
  page.setDefaultTimeout(10000);
  const home = mkdtempSync(join(tmpdir(), "echo-panel-"));
  const { python, env, url, start, close } = await panelTest(home);
  const hostProcesses = new Set();
  function connectHost(config, clientInfo) {
    const proc = spawn(
      python,
      ["-m", "echomemo.cli", "mcp", "--config", config],
      {
        env,
        stdio: ["pipe", "pipe", "inherit"],
      },
    );
    hostProcesses.add(proc);
    const lines = createInterface({ input: proc.stdout });
    const send = (message) =>
      proc.stdin.write(JSON.stringify({ jsonrpc: "2.0", ...message }) + "\n");
    const initialized = Promise.race([
      once(lines, "line"),
      once(proc, "exit").then(([code]) => {
        throw new Error(
          `MCP test host exited before initialization (exit ${code})`,
        );
      }),
    ]).then(([line]) => {
      expect(JSON.parse(line).result.serverInfo.name).toBe("echomemo");
      send({ method: "notifications/initialized" });
    });
    send({
      id: 1,
      method: "initialize",
      params: { protocolVersion: "2025-11-25", capabilities: {}, clientInfo },
    });
    return { proc, initialized };
  }
  async function disconnectHost(proc) {
    const exited = once(proc, "exit");
    proc.stdin.end();
    expect(await exited).toEqual([0, null]);
    hostProcesses.delete(proc);
  }
  try {
    for (const name of ["north", "south"])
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
          name,
          "--sample",
          name,
        ],
        { env },
      );
    const config = (n) => join(home, "demo", n, "config.toml");
    for (const n of ["north", "south"])
      execFileSync(
        python,
        ["-m", "echomemo.cli", "boot", "--offline", "--config", config(n)],
        { env },
      );
    await start(config("north"), config("south"));
    await test.step("a browser without scripts still explains how to open the workbench", async () => {
      const plain = await browser.newPage({ javaScriptEnabled: false });
      try {
        await plain.goto(url);
        const help = plain.getByRole("region", { name: "打开工作台" });
        await expect(help).toBeVisible();
        await expect(help).toContainText("复制地址栏中的完整网址");
        await expect(help).toContainText("无需重新导入记忆");
      } finally {
        await plain.close();
      }
    });
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("request", (r) => {
      if (!r.url().startsWith(url + "/")) errors.push(r.url());
    });
    await page.goto(url);
    const btn = (name) => page.getByRole("button", { name, exact: true });
    await expect(btn("助手连接")).toBeVisible();
    await expect(page.locator(".launch-help")).toBeHidden();
    await test.step("show real MCP connections before and after selecting a role", async () => {
      const toggle = btn("助手连接");
      const connections = page.getByRole("region", {
        name: "助手连接",
        exact: true,
      });
      const hosts = connections.getByRole("listitem");
      await toggle.click();
      await expect(connections).toContainText("当前没有助手接入");
      const name = "Workbench test host";
      const north = () =>
        connectHost(config("north"), {
          name: "workbench-test",
          title: name,
          version: "1.2.3",
        });
      const clients = [
        north(),
        north(),
        connectHost(config("south"), { name, version: "" }),
      ];
      await Promise.all(clients.map(({ initialized }) => initialized));
      await expect(connections).toContainText("当前有 3 个连接");
      await expect(hosts).toHaveCount(2);
      await expect(hosts.filter({ hasText: "北站助手" })).toHaveText(
        /Workbench test host.*1\.2\.3.*北站助手.*2 个连接/,
      );
      await expect(hosts.filter({ hasText: "南站助手" })).toContainText(name);
      await expect(hosts.filter({ hasText: "南站助手" })).not.toContainText(
        "1.2.3",
      );

      await page.keyboard.press("Escape");
      await page.locator("main button").filter({ hasText: "north" }).click();
      await expect(page.locator(".paper")).toContainText("黄铜风向标");
      await toggle.click();
      await expect(hosts.filter({ hasText: "南站助手" })).toBeVisible();
      await page.setViewportSize({ width: 390, height: 844 });
      await expect(toggle).toBeInViewport();
      await expect(connections).toBeInViewport();
      await page.screenshot({ path: info.outputPath("hosts-narrow.png") });
      await page.setViewportSize({ width: 1440, height: 900 });

      // A background tab should make no periodic requests, then refresh both
      // its selection and its connection count immediately on return.
      const polls = [];
      const track = (request) => {
        if (/\/panel\/(view|connections)$/.test(request.url()))
          polls.push(request.url().split("/").pop());
      };
      await page.evaluate(() => {
        Object.defineProperty(document, "hidden", {
          configurable: true,
          value: true,
        });
        document.dispatchEvent(new Event("visibilitychange"));
      });
      page.on("request", track);
      await disconnectHost(clients[0].proc);
      await page.waitForTimeout(2800);
      expect(polls).toEqual([]);
      await page.evaluate(() => {
        delete document.hidden;
        document.dispatchEvent(new Event("visibilitychange"));
      });
      await expect
        .poll(() => polls.slice().sort())
        .toEqual(["connections", "view"]);
      page.off("request", track);
      await expect(connections).toContainText("当前有 2 个连接");
      await expect(hosts.filter({ hasText: "北站助手" })).not.toContainText(
        "2 个连接",
      );
      for (const { proc } of clients.slice(1)) await disconnectHost(proc);
      await expect(connections).toContainText("当前没有助手接入");
      await page.route("**/panel/connections", (route) =>
        route.fulfill({ status: 503, json: {} }),
      );
      await expect(connections).toContainText("暂时无法查看助手连接");
      await expect(connections).not.toContainText("当前没有助手接入");
      await page.unroute("**/panel/connections");
      await expect(connections).toContainText("当前没有助手接入");
      await page.keyboard.press("Escape");
    });
    const panelEnv = {
      ...env,
      [process.platform === "win32" ? "LOCALAPPDATA" : "XDG_STATE_HOME"]: join(
        home,
        "Local State",
      ),
    };
    const entry = execFileSync(
      python,
      [
        "-m",
        "echomemo.cli",
        "panel",
        "start",
        "--config",
        config("south"),
        "--also-config",
        config("north"),
      ],
      { env: panelEnv, encoding: "utf8" },
    ).trim();
    expect(entry).toMatch(/^Foreground service ready at /);
    const launchUrl = entry.split(" ready at ")[1];
    const staleUrl = new URL(launchUrl);
    staleUrl.hash = staleUrl.hash.replace(
      /fingerprint=.*/,
      "fingerprint=stale",
    );
    await page.goto(staleUrl.href);
    await page.reload();
    await expect(page.getByRole("alert")).toContainText(
      "快捷入口指向的角色已变化",
    );
    await expect(page.locator(".paper")).toHaveCount(0);
    await page.goto(launchUrl);
    await page.reload();
    await expect(page.locator(".paper")).toContainText("雨量桶");
    await expect(page.locator(".paper")).not.toContainText("黄铜风向标");
    expect(
      execFileSync(
        python,
        ["-m", "echomemo.cli", "panel", "stop", "--config", config("south")],
        { env: panelEnv, encoding: "utf8" },
      ),
    ).toContain("A foreground service stops with Ctrl+C.");
    expect((await fetch(url + "/health")).status).toBe(200);
    await page.getByLabel("切换角色").selectOption({ index: 1 });
    await expect(page.locator(".paper")).toContainText("黄铜风向标");
    await page.reload();
    await expect(page.locator(".paper")).toContainText("黄铜风向标");
    await page.goto(url);
    await page.getByLabel("切换角色").selectOption({ index: 1 });
    await expect(page.locator(".paper")).toContainText("黄铜风向标");
    await test.step("open a role's graph, read a node and return to its viewport", async () => {
      const nav = page.getByRole("navigation", { name: "工作台" });
      const graphTab = nav.getByRole("button", { name: "图谱" });
      const title = await page.locator(".paper h1").innerText();
      const left = (await nav.boundingBox()).x;
      await expect(nav).toHaveCSS("gap", "6px");
      await graphTab.click();
      await expect(graphTab).toHaveAttribute("aria-current", "page");
      expect((await nav.boundingBox()).x).toBe(left);
      const graph = page.getByRole("main", { name: "图谱" });
      const node = graph.getByRole("button", { name: title, exact: true });
      await expect(node).toBeVisible();
      await btn("放大图谱").click();
      const viewport = await graph
        .locator(".graphWorld")
        .getAttribute("transform");
      await node.focus();
      await node.press("Enter");
      await expect(page.locator(".paper h1")).toHaveText(title);
      await btn("返回图谱").click();
      await expect(graph.locator(".graphWorld")).toHaveAttribute(
        "transform",
        viewport,
      );
      // The ordinary directory poll may receive a new title while the graph stays open.
      const dir = join(home, "demo", "north", "Memory", "00_Topics");
      const note = join(
        dir,
        readdirSync(dir).find((name) => name.endsWith(".md")),
      );
      const original = readFileSync(note, "utf8");
      const revised = "北站图谱刷新验证";
      const indexedTitle = (expected) =>
        page.waitForResponse(
          async (response) =>
            response.url().endsWith("/panel/view") &&
            response.ok() &&
            (await response.json()).nodes?.some(
              (row) => row.title === expected,
            ),
        );
      const changed = indexedTitle(revised);
      writeFileSync(note, original.replace("# " + title, "# " + revised));
      await changed;
      await expect(node).toBeVisible();
      await graph.getByRole("button", { name: "刷新", exact: true }).click();
      await expect(
        graph.getByRole("button", { name: revised, exact: true }),
      ).toBeVisible();
      const restored = indexedTitle(title);
      writeFileSync(note, original);
      await restored;
      await page.getByLabel("切换角色").selectOption({ index: 2 });
      // Both fixtures have the same node ID and title. The body identifies the source.
      await node.click();
      await expect(page.locator(".paper")).toContainText("雨量桶");
      await btn("返回图谱").click();
      await page.getByLabel("切换角色").selectOption({ index: 1 });
      await expect(node).toBeVisible();
      for (const width of [390, 1121, 1161, 1440]) {
        await page.setViewportSize({ width, height: 900 });
        expect(
          await page.locator("header").evaluate((el) => el.scrollWidth),
        ).toBe(width);
        await expect(
          nav.getByRole("button", { name: "使用说明" }),
        ).toBeInViewport();
      }
      await btn("阅读").click();
      await expect(page.locator(".paper")).toContainText("黄铜风向标");
    });
    await page.screenshot({ path: info.outputPath("paper.png") });
    const brand = btn("EchoMemo");
    await brand.hover();
    await expect(brand).toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
    const animations = () =>
      brand.evaluate((el) =>
        el.getAnimations({ subtree: true }).map((a) => a.animationName),
      );
    await page.emulateMedia({ reducedMotion: "no-preference" });
    expect(await animations()).toEqual([]);
    await brand.locator("svg").click();
    expect(await animations()).toContain("echo-ripple");
    const firstPulse = await brand.locator("svg").elementHandle();
    await brand.click({ position: { x: 65, y: 19 } });
    expect(await firstPulse.evaluate((el) => el.isConnected)).toBe(false);
    expect(await animations()).toContain("echo-ripple");
    await expect.poll(animations).toEqual([]);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await brand.press("Enter");
    expect(await animations()).toEqual(["echo-tint"]);
    await page.emulateMedia({ reducedMotion: "no-preference" });
    for (const theme of ["清墨石板", "燕麦暖砂", "深雾石板", "松烟墨青"])
      await btn(theme).click();
    await btn("文件夹").click();
    await expect(page.locator("nav")).toContainText("00_Topics");
    await btn("主题树").click();
    await btn("编辑").click();
    await expect(btn("活跃")).toHaveAttribute("aria-pressed", "true");
    await expect(
      page.getByText("活跃 = 当前生效中的记忆，不以最近是否常聊为准。"),
    ).toHaveCount(0);
    await btn("暂停").click();
    const body = page.getByLabel("Markdown 正文");
    await body.fill((await body.inputValue()) + "\n本地草稿\n");
    const role = page.getByLabel("切换角色");
    await role.selectOption({ index: 2 });
    await btn("保留草稿").click();
    await expect(page.locator(".paper")).toContainText("雨量桶");
    await role.selectOption({ index: 1 });
    await expect(body).toHaveValue(/本地草稿/);
    const dir = join(home, "demo", "north", "Memory", "00_Topics");
    const file = join(
      dir,
      readdirSync(dir).find((x) => x.endsWith(".md")),
    );
    writeFileSync(file, readFileSync(file, "utf8") + "\n外部修订\n");
    await btn("核对版本").click({ timeout: 12000 });
    await expect(page.locator("dialog")).toContainText("外部修订");
    await page
      .getByLabel("合并正文")
      .fill((await body.inputValue()) + "\n外部修订\n");
    await page.screenshot({ path: info.outputPath("compare.png") });
    await btn("继续编辑").click();
    await page.keyboard.press("Control+s");
    await expect(page.getByRole("status")).toContainText("已保存");
    await expect(page.locator(".paper")).toContainText("本地草稿");
    expect(readFileSync(file, "utf8")).toContain("外部修订");
    expect(readFileSync(file, "utf8")).toContain("paused");
    await page.setViewportSize({ width: 960, height: 800 });
    await page.reload();
    await expect(page.locator(".paper")).toContainText("本地草稿");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "pine");
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBe(960);
    await page.screenshot({ path: info.outputPath("split.png") });
    for (const width of [1100, 1200, 1280]) {
      await page.setViewportSize({ width, height: 800 });
      expect(
        await page.locator("header").evaluate((el) => el.scrollWidth),
      ).toBe(width);
    }
    await page.setViewportSize({ width: 1440, height: 900 });
    await btn("宣纸青岚").click();
    await btn("新建记忆").click();
    const dialog = page.getByRole("dialog");
    const newBody = dialog.getByRole("textbox", { name: "正文", exact: true });
    const insertTemplate = dialog.getByRole("button", { name: "插入模板" });
    await expect(newBody).toHaveValue("");
    await expect(insertTemplate).toHaveCount(0);
    await btn("主题").click();
    await expect(newBody).toHaveValue("");
    await dialog.getByLabel("标题", { exact: true }).fill("潮间带观测");
    const topicType = dialog.getByLabel("主题类型");
    await topicType.selectOption("project");
    await expect(newBody).toHaveValue("");
    const topicText = "记录潮间带鸟类。";
    await newBody.fill(topicText);
    await topicType.selectOption("general");
    await expect(newBody).toHaveValue(topicText);
    await topicType.selectOption("project");
    await insertTemplate.click();
    await expect(newBody).toHaveValue(
      /^记录潮间带鸟类。\n\n## 当前进展与计划[\s\S]*## 背景与核心约定/,
    );
    await dialog.getByLabel("摘要").fill("潮间带观测计划");
    await dialog.getByLabel("关键词").fill("潮间带");
    await dialog.getByLabel("分组", { exact: true }).selectOption("new");
    await dialog.getByLabel("新分组名称").fill("海岸研究");
    await page.screenshot({ path: info.outputPath("create.png") });
    await btn("创建并打开").click();
    await expect(page.locator("main h1")).toHaveText("潮间带观测");
    await btn("新建记忆").click();
    await dialog.getByLabel("标题", { exact: true }).fill("退潮后的第一群访客");
    await dialog.getByLabel("摘要").fill("退潮时观察白鹭");
    await dialog.getByLabel("关键词").fill("浅滩");
    await dialog
      .getByRole("textbox", { name: "正文", exact: true })
      .fill("潮水退去后，三只白鹭落在浅滩。");
    await dialog.locator("summary").filter({ hasText: "日期与编号" }).click();
    await dialog.getByLabel("事件日期").fill("2026-11-28");
    await btn("创建并打开").click();
    await expect(page.locator(".paper")).toContainText("白鹭");
    await btn("移入回收站").click();
    await dialog.getByLabel("原因（可选）").fill("复核原始观测");
    await btn("确认移入回收站").click();
    await expect(page.getByRole("status")).toContainText("已移入回收站");
    await expect(page.locator("main h1")).toHaveText("交接备忘");
    await btn("查看回收站").click();
    await expect(btn("回收站")).toHaveAttribute("aria-pressed", "true");
    await page.getByLabel("按原名或编号查找").fill("第一群");
    await expect(page.locator(".trashDetail")).toContainText("复核原始观测");
    await expect(page.locator(".trashDocument")).toContainText("三只白鹭");
    await page.getByText("查看完整 Markdown 原文").click();
    await expect(page.locator(".trashPage pre")).toContainText("三只白鹭");
    await page.getByText("查看完整 Markdown 原文").click();
    await page.screenshot({ path: info.outputPath("trash.png") });
    await btn("恢复这一篇").click();
    await btn("确认恢复这一篇").click();
    await expect(page.locator(".paper")).toContainText("三只白鹭");
    await expect(page.getByRole("status")).toContainText("已恢复记忆");
    await btn("关闭提示").click();
    await btn("整理").click();
    await btn("浏览").click();
    await btn("阅读").click();
    await btn("记忆属性").click();
    await btn("编辑").click();
    await page.getByLabel("摘要", { exact: true }).fill("观察浅滩上的白鹭");
    const keywords = page.getByLabel("关键词", { exact: true });
    await expect(keywords).toHaveAttribute("placeholder", "添加关键词");
    await page
      .getByRole("button", { name: "移除关键词 浅滩", exact: true })
      .click();
    await keywords.fill("白鹭,退潮，海岸、浅滩");
    const summaryBox = await page
      .getByLabel("摘要", { exact: true })
      .boundingBox();
    await keywords.press("Enter");
    await expect(page.locator(".wordName")).toContainText([
      "白鹭",
      "退潮",
      "海岸",
      "浅滩",
    ]);
    const keywordBox = await page.locator(".wordTray").boundingBox();
    expect([summaryBox.x, summaryBox.width]).toEqual([
      keywordBox.x,
      keywordBox.width,
    ]);
    const headings = page.locator(".split > section > h2");
    await expect(headings).toHaveText(["正文编辑", "实时预览"]);
    expect((await headings.first().boundingBox()).y).toBe(
      (await headings.last().boundingBox()).y,
    );
    await btn("分栏预览").click();
    await expect(headings).toHaveCount(0);
    await btn("分栏预览").click();
    await expect(headings).toHaveCount(2);
    await page.screenshot({ path: info.outputPath("editor-layout.png") });
    await btn("添加主题").click();
    await page.locator(".chipPicker").getByText("交接备忘").click();
    await page.screenshot({ path: info.outputPath("edit.png") });
    await btn("保存").click();
    await expect(page.locator(".parentLink")).toHaveCount(2);
    await expect(page.locator(".summaryText")).toContainText("摘要");
    await expect(page.locator(".toast")).toHaveCount(0);
    await expect(
      page.getByRole("link", { name: "在 Obsidian 中打开" }),
    ).toBeVisible();
    await page.evaluate(() => {
      const paper = document.querySelector(".paper article:last-of-type"),
        button = document.querySelector(".newMemory"),
        y = paper.getBoundingClientRect().top;
      window.glitches = [];
      const watch = () => {
        if (
          !paper.isConnected ||
          paper.getBoundingClientRect().top !== y ||
          getComputedStyle(button).opacity !== "1" ||
          document.querySelector("[role=status]")
        )
          window.glitches.push("layout");
        window.frame = requestAnimationFrame(watch);
      };
      watch();
    });
    await btn("暂停").click();
    await expect(btn("暂停")).toHaveAttribute("aria-pressed", "true");
    await expect(btn("编辑")).toBeEnabled();
    const slider = page.getByRole("slider");
    const end = (await slider.inputValue()) === "5" ? 1 : 5;
    const box = await slider.boundingBox();
    const colors = new Set();
    let writes = 0;
    const countSave = (r) => {
      if (r.url().endsWith("/panel/save")) writes++;
    };
    page.on("request", countSave);
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    for (const step of end === 5 ? [1, 2, 3, 4, 5] : [5, 4, 3, 2, 1]) {
      await page.mouse.move(
        box.x + 5 + ((box.width - 10) * (step - 1)) / 4,
        box.y + box.height / 2,
      );
      await expect(slider).toHaveValue(String(step));
      colors.add(
        await slider.evaluate(
          (n) =>
            getComputedStyle(n, "::-webkit-slider-runnable-track")
              .backgroundImage +
            " " +
            getComputedStyle(n).getPropertyValue("--level-color"),
        ),
      );
    }
    expect(colors.size).toBe(5);
    expect(writes).toBe(0);
    await page.mouse.up();
    await expect.poll(() => writes).toBe(1);
    page.off("request", countSave);
    await expect(slider).toHaveValue(String(end));
    await expect(btn("编辑")).toBeEnabled();
    expect(
      await page.evaluate(() => {
        cancelAnimationFrame(window.frame);
        return window.glitches;
      }),
    ).toEqual([]);
    await page.screenshot({ path: info.outputPath("reading.png") });
    await expect(page.locator(".keyTerms span")).toHaveText([
      "#白鹭",
      "#退潮",
      "#海岸",
      "#浅滩",
    ]);
    await btn("编辑").click();
    await page.locator(".chip").filter({ hasText: "交接备忘" }).hover();
    await btn("移出交接备忘").click();
    await btn("确认移出").click();
    await btn("保存").click();
    await expect(page.locator(".parentLink")).toHaveCount(1);
    await btn("主题树").click();
    const readingTree = page.getByRole("navigation", { name: "记忆目录" });
    const readingChild = readingTree.getByRole("button", {
      name: /退潮后的第一群访客/,
    });
    await expect(readingChild.first()).toBeVisible();
    await btn("折叠所有主题").click();
    await expect(readingChild).toHaveCount(0);
    await expect(page.locator("main h1")).toHaveText("退潮后的第一群访客");
    await btn("展开所有主题").click();
    await expect(readingChild.first()).toBeVisible();
    await btn("折叠所有主题").click();
    await btn("展开潮间带观测").click();
    await expect(readingChild.first()).toBeVisible();
    await btn("时间轴").click();
    await expect(btn("折叠所有主题")).toHaveCount(0);
    await expect(page.locator("nav")).toContainText("2026-11");
    await expect(
      page.locator("nav .day + .lucide-file-text").first(),
    ).toBeVisible();
    await expect(
      page.locator("nav .day + .lucide-layers").first(),
    ).toBeVisible();
    await page.screenshot({ path: info.outputPath("timeline.png") });

    const search = page.getByRole("searchbox");
    await search.fill("白鹭");
    const hit = page.locator("nav .leaf").first();
    await expect(hit).toHaveAttribute("title", /浅滩/);
    await expect(
      hit.locator(".dot + .lucide-file-text + .truncate"),
    ).toBeVisible();
    await expect(hit.locator(".day")).toHaveCount(0);
    await expect(hit).not.toContainText(".md");
    await page
      .locator(".left")
      .first()
      .screenshot({ path: info.outputPath("sidebar-search.png") });
    await search.fill("");
    await btn("整理").click();
    {
      await btn("整理指南").click();
      const guide = page.locator(".dreamGuide");
      await expect(
        guide.getByRole("heading", { name: "整理指南", exact: true }),
      ).toBeVisible();
      const preview = guide.getByLabel("指南原文");
      await expect(guide.locator(".guideDocument article h1")).toBeVisible();
      await expect(preview).not.toBeVisible();
      await expect(preview).toContainText("## 二、一轮整理怎么走");
      await expect(preview).toContainText("recent_rounds=1");
      await expect(preview).toContainText("include_meta=true");
      const original = await preview.textContent();
      await page.screenshot({ path: info.outputPath("dream-guide.png") });
      await btn("编辑").click();
      await guide.getByLabel("编辑整理指南").fill("沿相册的旧名查找。");
      await btn("阅读").click();
      await expect(page.locator("main h1")).toBeVisible();
      await btn("整理").click();
      expect(
        await page.evaluate(
          () =>
            !window.dispatchEvent(
              new Event("beforeunload", { cancelable: true }),
            ),
        ),
      ).toBe(true);
      await btn("浏览").click();
      await btn("整理指南").click();
      await expect(guide.getByLabel("编辑整理指南")).toHaveValue(
        "沿相册的旧名查找。",
      );
      await page
        .getByRole("combobox", { name: "切换角色" })
        .selectOption({ index: 2 });
      await expect(
        page.getByRole("dialog", { name: "切换到「南站助手」？" }),
      ).toBeVisible();
      await btn("返回编辑").click();
      await expect(guide.getByLabel("编辑整理指南")).toHaveValue(
        "沿相册的旧名查找。",
      );
      await btn("保存指南").click();
      await expect(preview).toHaveText("沿相册的旧名查找。");
      await btn("对照").click();
      await btn("恢复默认").click();
      await btn("保存指南").click();
      // The default draft is visible before saving completes and resets the view.
      await expect(guide.getByRole("status")).toContainText("已保存");
      await expect(preview).toHaveText(original);
      await btn("对照").click();
      await guide.getByLabel("对照版本").selectOption({ index: 2 });
      await btn("使用所选版本").click();
      await expect(preview).toHaveText("沿相册的旧名查找。");
      await btn("保存指南").click();
      await expect(guide.getByRole("status")).toContainText("已保存");
      await btn("浏览").click();
    }
    const tree = page.locator(".organizing:visible");
    const listHeight = () => tree.evaluate((el) => el.clientHeight);
    await expect(btn("展开概览")).toHaveAttribute("aria-expanded", "false");
    await expect(page.locator(".overviewSummary")).toContainText("记忆总数");
    const compactHeight = await listHeight();
    await btn("展开概览").click();
    const libraryCard = page.getByRole("region", {
      name: "记忆库",
      exact: true,
    });
    const progressCard = page.getByRole("region", { name: "整理进度" });
    await expect(libraryCard.locator(".overviewLead")).toContainText(
      "记忆总条数",
    );
    const totalMemories = Number(
      (await libraryCard.locator(".overviewLead dd").innerText()).replace(
        /[^\d]/g,
        "",
      ),
    );
    expect(totalMemories).toBeGreaterThan(0);
    await expect(progressCard).toContainText("待整理");
    expect(await listHeight()).toBeLessThan(compactHeight - 100);
    await btn("收起概览").click();
    await expect(libraryCard).not.toBeVisible();
    expect(await listHeight()).toBe(compactHeight);
    await expect(btn("待核对")).toHaveCount(0);
    await btn("浏览").click();
    await expect(dialog).toHaveCount(0);
    await expect(btn("整理")).toHaveAttribute("aria-current", "page");
    await expect(tree.getByRole("switch")).toHaveCount(0);
    await expect(tree.locator("input:checked")).toHaveCount(0);
    await btn("时间轴").click();
    await expect(
      tree.locator(".branchGroup").filter({ hasText: "2026-11" }),
    ).toHaveCount(1);
    await btn("文件夹").click();
    await expect(tree).toContainText("00_Topics");
    await btn("自定义").click();
    const facts = tree.locator(".organizeTree .rowFacts");
    await expect(facts).toHaveCount(3);
    await btn("按重要度排序").click();
    await btn("按生命周期排序").click();
    await btn("按常驻排序").click();
    await expect(btn("按常驻排序")).toContainText("3");
    const levels = () =>
      facts
        .locator(".importanceFact")
        .allTextContents()
        .then((v) => v.map(Number));
    expect(await levels()).toEqual([...(await levels())].sort((a, b) => b - a));
    await btn("按重要度排序").click();
    expect(await levels()).toEqual([...(await levels())].sort((a, b) => a - b));
    await btn("按重要度排序").click();
    await expect(btn("按生命周期排序")).toContainText("1");
    await expect(btn("已常驻")).toHaveCount(0);
    await btn("全文常驻").click();
    await btn("概要常驻").click();
    await expect(btn("全文常驻")).toHaveAttribute("aria-pressed", "true");
    await expect(btn("概要常驻")).toHaveAttribute("aria-pressed", "true");
    await expect(facts).toHaveCount(1);
    await expect(facts).toContainText("全文常驻");
    await btn("全文常驻").click();
    await expect(facts).toHaveCount(0);
    await btn("按需").click();
    await expect(facts).toHaveCount(2);
    await expect(btn("概要常驻")).toHaveAttribute("aria-pressed", "true");
    await tree
      .getByRole("group", { name: "筛选常驻" })
      .getByText("全部")
      .click();
    await expect(facts).toHaveCount(3);
    await btn("按需").click();
    await btn("暂停").click();
    await btn(String(end)).click();
    await expect(facts).toHaveCount(1);
    await expect(facts).toContainText("暂停");
    await tree.getByRole("button", { name: /全选结果/ }).click();
    await btn("阅读「退潮后的第一群访客」").click();
    await expect(page.locator("main h1")).toHaveText("退潮后的第一群访客");
    await btn("整理").click();
    await expect(btn("自定义")).toHaveAttribute("aria-pressed", "true");
    await expect(facts).toHaveCount(1);
    await expect(tree.locator("input:checked")).toHaveCount(1);
    await btn("清空选择").click();
    await btn("重置筛选和排序").click();
    await btn("按重要度排序").click();
    await btn("按生命周期排序").click();
    await page.screenshot({ path: info.outputPath("custom.png") });
    await btn("主题树").click();
    const organizeChild = tree.getByRole("checkbox", {
      name: /退潮后的第一群访客/,
    });
    await organizeChild.first().check();
    await btn("折叠所有主题").click();
    await expect(organizeChild).toHaveCount(0);
    await expect(tree).toContainText("已选 0 个主题 · 1 篇记忆");
    await btn("展开所有主题").click();
    await expect(organizeChild.first()).toBeChecked();
    await btn("折叠所有主题").click();
    await btn("展开潮间带观测").click();
    await expect(organizeChild.first()).toBeChecked();
    await btn("调入主题").click();
    await dialog
      .locator(".choices")
      .getByLabel(/交接备忘/)
      .check();
    await btn("预览变更").click();
    await expect(dialog).toContainText("核对变更");
    await expect(dialog.locator(".diffBadges .add")).toHaveText("交接备忘");
    await expect(dialog.locator(".diffBadges .neutral")).toHaveText(
      "潮间带观测",
    );
    await page.screenshot({ path: info.outputPath("preview.png") });
    await btn("确认写入").click();
    await btn("阅读").click();
    await expect(page.locator(".right")).toContainText("交接备忘");
    await page.locator(".parentLink").filter({ hasText: "潮间带观测" }).click();
    await btn("已归档").click();
    await btn("预览变更").click();
    await expect(dialog).toContainText("变更 1 项");
    await expect(dialog).toContainText("不变 1 项");
    await expect(dialog.locator(".keptRow")).toContainText(
      "退潮后的第一群访客",
    );
    await page.screenshot({ path: info.outputPath("retained.png") });
    await btn("返回修改").click();
    await btn("取消").click();
    await btn("整理").click();
    await tree.getByRole("checkbox", { name: /潮间带观测/ }).check();
    await tree.getByRole("button", { name: "全选记忆" }).last().click();
    await expect(btn("调出所选主题")).toBeVisible();
    await expect(
      tree.getByRole("checkbox", { name: /退潮后的第一群访客/ }).first(),
    ).toBeChecked();
    await page.screenshot({ path: info.outputPath("tree.png") });
    await btn("清空选择").click();
    await tree.getByRole("checkbox", { name: /潮间带观测/ }).check();
    await btn("分组").click();
    await btn("预览变更").click();
    await expect(dialog).toContainText("全部保持原样");
    await expect(btn("确认写入")).toHaveCount(0);
    await btn("关闭").click();
    await btn("合并主题").click();
    await dialog
      .getByRole("combobox", { name: "合并到" })
      .selectOption("demo_core");
    await btn("预览变更").click();
    await expect(
      dialog.getByRole("heading", { name: "核对变更" }),
    ).toBeVisible();
    await expect(dialog).toContainText("归档");
    await page.screenshot({ path: info.outputPath("merge.png") });
    await btn("确认写入").click();
    await btn("阅读").click();
    await btn("主题树").click();
    await page
      .locator("nav button")
      .filter({ hasText: "交接备忘" })
      .first()
      .click();
    await expect(page.locator(".relations")).toContainText("潮间带观测");
    await page.locator(".relations button").first().click();
    await expect(page.locator("main h1")).toHaveText("潮间带观测");
    await btn("整理").click();
    await tree.getByRole("checkbox", { name: /潮间带观测/ }).check();
    await tree
      .getByRole("checkbox", { name: /退潮后的第一群访客/ })
      .first()
      .check();
    await expect(btn("调入所选主题")).toBeVisible();
    await expect(btn("调出所选主题")).toHaveCount(0);
    await expect(btn("合并主题")).toHaveCount(0);
    await page.screenshot({ path: info.outputPath("organize.png") });
    await btn("归档").click();
    await page.screenshot({ path: info.outputPath("archive.png") });
    await btn("预览变更").click();
    await btn("确认归档").click();
    await expect(dialog).toHaveCount(0);
    await btn("阅读").click();
    await btn("选择或新建分组").click();
    await page.getByLabel("查找或新建分组").fill("临时分组");
    await btn("新建「临时分组」").click();
    await expect(page.locator(".groupLink")).toHaveText("临时分组");
    await page.locator(".chip").hover();
    await btn("移出临时分组").click();
    await btn("确认移出").click();
    await expect(page.locator(".groupLink")).toHaveCount(0);
    await btn("召回").click();
    await expect(
      page.getByRole("group", { name: "召回页面" }).getByRole("button"),
    ).toHaveText(["唤醒设置", "召回设置", "召回测试"]);
    await btn("召回设置").click();
    await page.getByText("配置向量接口", { exact: true }).click();
    const settings = page.getByRole("region", { name: "召回设置" });
    await expect(settings.getByText("主动回忆 · Agentic RAG")).toBeVisible();
    await expect(
      settings.getByText("关键词搜索", { exact: true }),
    ).toBeVisible();
    await expect(settings.getByText(/SQLite FTS5 全文搜索引擎/)).toBeVisible();
    await expect(settings.getByText("语义搜索·向量")).toBeVisible();
    await expect(settings.getByText("未启用", { exact: true })).toBeVisible();
    await expect(btn("保存并启用向量")).toBeDisabled();
    const toggle = page.getByRole("switch", { name: "启用线索学习" });
    const paths = page.getByRole("region", { name: "线索学习设置" });
    await expect(toggle).not.toBeChecked();
    await expect(paths.locator(".panelHeading p")).toHaveText(
      "精读后提示过去常接着读的记忆。尚未证实能改善回答。",
    );
    await expect(paths.getByText(/尚未证实能改善回答/)).toHaveCount(1);
    await expect(
      paths.getByText(/修改后自动保存|哪些阅读会被记录/),
    ).toHaveCount(0);
    await expect(page.getByText("实验功能", { exact: true })).toBeVisible();
    await toggle.click();
    await expect(toggle).toBeChecked();
    await page.getByLabel("每次精读后的建议").selectOption("0");
    await expect(page.getByText(/仅学习已开启/)).toBeVisible();
    await page.screenshot({ path: info.outputPath("reading-paths.png") });
    await btn("唤醒设置").click();
    await btn("召回设置").click();
    await expect(page.getByLabel("每次精读后的建议")).toHaveValue("0");
    await btn("清除学习记录").click();
    await btn("确认关闭并清除").click();
    await expect(toggle).not.toBeChecked();
    await btn("唤醒设置").click();
    const payload = page.locator("#wakeBody");
    await expect(page.getByLabel("唤醒开场白")).toBeVisible();
    await expect(page.locator(".wakeSections section").first()).toBeVisible();
    await expect(payload).not.toBeVisible();
    const original = await payload.textContent();
    const total = Math.ceil(Buffer.byteLength(original) / 3);
    await page.getByLabel("参考预算").fill(String(total));
    await expect(page.getByText("刚好用满参考预算")).toBeVisible();
    await page.getByLabel("参考预算").fill(String(Math.floor(total * 0.7)));
    await expect(page.getByText(/仍会完整发送/)).toBeVisible();
    await expect(page.locator(".excess")).toBeVisible();
    await page.screenshot({ path: info.outputPath("over.png") });
    expect(original).toContain("你是「北站助手」。");
    const opening = page.getByLabel("唤醒开场白");
    await expect(opening).toHaveValue(
      "你是「{角色名}」。你称呼对方为「{用户称呼}」。\n以下是你的记忆。",
    );
    const roleDate = /当前日期：\d{4}-\d{2}-\d{2}（UTC）/;
    const datedOpening = (note) =>
      new RegExp("^<inner_memory>\n" + note + "\n" + roleDate.source + "$");
    await expect(page.locator("#wake-opening")).toContainText(roleDate);
    expect(original.split("\n\n")[0]).toMatch(
      datedOpening("你是「北站助手」。\n以下是你的记忆。"),
    );
    expect(original).not.toMatch(/memory_(browse|recall|read)\b/);
    expect(original).not.toContain("称呼对方");
    expect(await payload.textContent()).toBe(original);
    await page.locator(".wakeLegend button").last().click();
    await expect(page.locator(".wakeSections section").last()).toBeFocused();
    await page.getByLabel("参考预算").fill("6000");
    await page.locator(".wakeLegend button").first().click();
    await expect(page.getByText(/剩余约/)).toBeVisible();
    await expect(page.locator(".unused")).toHaveCount(1);
    await page.locator(".wakeLine strong").click();
    await page.screenshot({ path: info.outputPath("wake.png") });
    await page.evaluate(() => {
      navigator.clipboard.writeText = async (text) => {
        window.copiedWake = text;
      };
    });
    await btn("复制全文").click();
    await expect(page.getByText("已复制全文")).toBeVisible();
    expect(await page.evaluate(() => window.copiedWake)).toBe(original);
    await btn("召回测试").click();
    await page.getByLabel("查找方式").selectOption("browse");
    await expect(page.getByLabel("目录范围")).toHaveValue("");
    await btn("运行召回").click();
    await expect(page.locator(".hits h2")).toContainText("本库 · 本页");
    await page.getByLabel("目录范围").selectOption("false");
    await page.getByText("更多条件", { exact: true }).click();
    await page.getByText("高级诊断条件", { exact: true }).click();
    await page.getByLabel("每页条数").fill("1");
    await btn("运行召回").click();
    await expect(page.locator(".hit").first()).toBeVisible();
    const firstTitle = await page.locator(".hit b").first().textContent();
    await page
      .locator(".panelPagination")
      .getByRole("button", { name: "下一页" })
      .click();
    await expect(page.locator(".panelPagination")).toContainText("第 2 页");
    await expect(page.locator(".hit b").first()).not.toHaveText(firstTitle);
    await page
      .locator(".panelPagination")
      .getByRole("button", { name: "上一页" })
      .click();
    await expect(page.locator(".hit b").first()).toHaveText(firstTitle);
    await page.getByText("更多条件", { exact: true }).click();
    await expect(
      page.getByLabel("查找方式").locator('option[value="vector"]'),
    ).toHaveText("语义搜索·向量");
    await page.getByLabel("查找方式").selectOption("vector");
    await expect(page.getByLabel("范围", { exact: true })).toBeDisabled();
    await expect(page.getByLabel("范围", { exact: true })).toHaveValue("self");
    await page.getByLabel("查询词").fill("交接备忘");
    await btn("运行召回").click();
    await expect(
      page.getByText("本角色未启用向量。", { exact: true }),
    ).toBeVisible();
    await page.getByLabel("查找方式").selectOption("keyword");
    await page.getByLabel("查询词").fill("交接备忘");
    await btn("运行召回").click();
    await expect(page.locator(".hit").first()).toContainText("交接备忘");
    await page.locator(".reasons summary").first().click();
    await expect(page.locator(".reasons").first()).toContainText("精确匹配");
    await page.locator(".reasons").first().scrollIntoViewIfNeeded();
    await page.screenshot({ path: info.outputPath("recall.png") });
    await page.locator(".hit button").first().click();
    await btn("返回召回测试").click();
    await expect(page.getByLabel("查询词")).toHaveValue("交接备忘");
    await page.getByText("更多条件").click();
    await page.getByLabel("事件止日").fill("1900-01-01");
    await expect(page.getByText(/以下仍是上一次的结果/)).toBeVisible();
    await btn("运行召回").click();
    await expect(page.getByText("本库 · 本页 0 条")).toBeVisible();
    await btn("唤醒设置").click();
    await expect(page.locator(".wakeSections section").first()).toBeVisible();
    await btn("整理").click();
    await btn("变更审查").click();
    await expect(page.getByText("此角色没有独立记忆仓")).toBeVisible();
    execFileSync("git", ["init", "-q", join(dir, "..")]);
    await btn("刷新").click();
    await page.locator(".fileChange button").first().click();
    await expect(page.locator(".patch")).toContainText("+---");
    const saved = readFileSync(file, "utf8");
    writeFileSync(file, saved.replace("黄铜风向标", "旧风向标"));
    execFileSync("git", ["-C", dir, "add", "--", file]);
    writeFileSync(file, saved);
    await btn("刷新").click();
    await page
      .locator(".fileChange button")
      .filter({ hasText: "交接备忘.md" })
      .click();
    await expect(
      page.locator(".patch .removed").filter({ hasText: "旧风向标" }),
    ).toBeVisible();
    await expect(page.locator(".patchPart").first()).not.toHaveAttribute(
      "open",
      "",
    );
    await page.screenshot({ path: info.outputPath("history.png") });
    await btn("浏览").click();
    for (const name of ["召回", "整理", "设置", "阅读"]) {
      await btn(name).click();
      await expect(btn(name)).toHaveAttribute("aria-current", "page");
    }

    await btn("召回").click();
    await page.getByLabel("近期范围").fill("14");
    const customOpening = "今天从这里开始。\n想想上次的约定。";
    await opening.fill(customOpening);
    await page.getByLabel("近期最多").fill("0");
    await page.getByLabel("动态主题最多").fill("3");
    writeFileSync(
      config("north"),
      readFileSync(config("north"), "utf8") +
        "\n[memory]\nrecent_window_days = 21 # external edit\n",
    );
    await btn("保存设置").click();
    await btn("重新载入设置").click();
    await expect(page.getByLabel("近期范围")).toHaveValue("14");
    await expect(page.getByText("已保存 21")).toBeVisible();
    await btn("保存设置").click();
    await expect
      .poll(() => readFileSync(config("north"), "utf8"))
      .toContain("14 # external edit");
    await expect(page.getByText(/已保存，下次唤醒生效/)).toBeVisible();
    await expect
      .poll(async () => (await payload.textContent()).split("\n\n")[0])
      .toMatch(datedOpening(customOpening));
    await expect(opening).toHaveValue(customOpening);
    await expect(page.locator("#wake-opening")).toContainText(roleDate);
    await page.screenshot({ path: info.outputPath("selection.png") });
    await page.locator(".wakeRules summary").click();
    await expect(page.getByText(/当前已关闭近期概要/)).toBeVisible();
    await expect(page.getByText(/按热度最多展开/)).toContainText("3 个");
    await btn("阅读").click();

    // Populate only the isolated fixture. Exercise a long list with a delayed response.
    const headers = { Origin: url, "X-EchoMemo-Panel": "1" };
    const [owner] = await (
      await page.request.post(url + "/panel/roles", { headers })
    ).json();
    for (let i = 0; i < 38; i++) {
      const res = await page.request.post(url + "/panel/create", {
        headers,
        data: {
          library: owner.library,
          fingerprint: owner.fingerprint,
          layer: "L_detail",
          summary: "海岸巡查",
          keywords: ["海岸"],
          title: "沿岸记录 " + String(i).padStart(2, "0"),
          content: "海岸巡查 " + i,
          request_id: "scroll-" + i,
        },
      });
      expect(res.ok()).toBeTruthy();
    }
    await btn("主题树").click();
    const nav = page.locator("nav");
    const row = nav.getByRole("button", { name: /沿岸记录 30/ });
    await row.scrollIntoViewIfNeeded();
    const before = await nav.evaluate((n) => n.scrollTop);
    expect(before).toBeGreaterThan(0);
    const oldTitle = await page.locator("main h1").innerText();
    let release;
    const gate = new Promise((resolve) => {
      release = resolve;
    });
    await page.route("**/panel/view", async (route) => {
      if (route.request().postDataJSON().node?.includes("30")) await gate;
      await route.continue();
    });
    await row.click();
    await expect(page.locator("main h1")).toHaveText(oldTitle);
    expect(await nav.evaluate((n) => n.scrollTop)).toBe(before);
    release();
    await expect(page.locator("main h1")).toHaveText("沿岸记录 30");
    expect(await nav.evaluate((n) => n.scrollTop)).toBe(before);
    // A slower previous selection must never replace the last click.
    let resume;
    const hold = new Promise((resolve) => {
      resume = resolve;
    });
    await page.route("**/panel/view", async (route) => {
      if (route.request().postDataJSON().node?.includes("31")) await hold;
      await route.continue().catch(() => {});
    });
    await nav.getByRole("button", { name: /沿岸记录 31/ }).click();
    await nav.getByRole("button", { name: /沿岸记录 32/ }).click();
    await expect(page.locator("main h1")).toHaveText("沿岸记录 32");
    resume();
    await expect(
      nav.getByRole("button", { name: /沿岸记录 32/ }),
    ).toHaveAttribute("aria-current", "page");
    await btn("添加主题").click();
    await page.locator(".chipPicker").getByText("新建主题").click();
    await dialog.getByLabel("标题", { exact: true }).fill("新潮汐记录");
    await dialog.getByLabel("摘要").fill("潮汐记录");
    await dialog.getByLabel("关键词").fill("潮汐");
    await dialog.getByLabel("正文").fill("记录每日潮汐。");
    await btn("创建并加入").click();
    await expect(page.locator(".parentLink")).toContainText("新潮汐记录");
    await expect(page.locator("main h1")).toHaveText("沿岸记录 32");
    await page.route(
      "**/panel/save",
      (r) =>
        r.fulfill({
          status: 400,
          json: { code: "write_failed", message: "测试保存失败" },
        }),
      { times: 1 },
    );
    await btn("暂停").click();
    const propertyError = page.locator(".right").getByRole("alert");
    await expect(propertyError).toContainText("测试保存失败");
    await expect(propertyError).toContainText("生命周期 · 暂停");
    await expect(btn("编辑")).toBeVisible();
    await btn("核对并重试").click();
    await expect(btn("暂停")).toHaveAttribute("aria-pressed", "true");
    await expect(propertyError).toHaveCount(0);
    await btn("整理").click();
    await btn("自定义").click();
    const jump = btn("阅读「沿岸记录 28」");
    await jump.scrollIntoViewIfNeeded();
    const scroll = await tree.evaluate((e) => e.scrollTop);
    expect(scroll).toBeGreaterThan(0);
    await jump.click();
    await expect(page.locator("main h1")).toHaveText("沿岸记录 28");
    await btn("整理").click();
    expect(await tree.evaluate((e) => e.scrollTop)).toBe(scroll);
    // Reopening from Organize always lands on the last document in Reading.
    await page.reload();
    await expect(btn("阅读")).toHaveAttribute("aria-current", "page");
    await expect(page.locator("main h1")).toHaveText("沿岸记录 28");
    // A missing remembered note falls back within the same library.
    await page.route(
      "**/panel/view",
      (route) =>
        route.fulfill({
          json: {
            revision: 1,
            selected: route.request().postDataJSON().node,
            doc: null,
            nodes: [],
            links: [],
          },
        }),
      { times: 1 },
    );
    await page.reload();
    await expect(page.locator(".paper")).toContainText("本地草稿");
    await role.selectOption({ index: 2 });
    await expect(page.locator(".paper")).toContainText("雨量桶");
    const reopened = await page.context().newPage();
    await reopened.goto(url);
    await expect(reopened.locator(".paper")).toContainText("雨量桶");
    await reopened.close();
    // An unavailable remembered role must not silently switch to another library.
    await page.route(
      "**/panel/roles",
      async (route) => {
        const response = await route.fetch(),
          roles = await response.json();
        roles[1].fingerprint = null;
        await route.fulfill({ response, json: roles });
      },
      { times: 1 },
    );
    await page.reload();
    await expect(
      page.getByRole("heading", { name: "选择记忆空间" }),
    ).toBeVisible();
    await page.route(
      "**/panel/roles",
      async (route) => {
        const response = await route.fetch(),
          roles = await response.json();
        await route.fulfill({ response, json: [roles[0]] });
      },
      { times: 1 },
    );
    await page.reload();
    await expect(
      page.getByRole("heading", { name: "选择记忆空间" }),
    ).toBeVisible();
    expect(errors).toEqual([]);
  } finally {
    for (const proc of hostProcesses) {
      if (proc.exitCode !== null || proc.signalCode !== null) continue;
      const done = once(proc, "exit");
      proc.kill();
      await done;
    }
    await close();
  }
});

test("keep a draft and recover workbench receipts after interrupted requests", async ({
  page,
}) => {
  test.setTimeout(90000);
  const home = mkdtempSync(join(tmpdir(), "echo-panel-retry-"));
  const { python, env, url, start, close } = await panelTest(home);
  const config = join(home, "demo", "solo", "config.toml");
  const run = (args) => execFileSync(python, args, { env, encoding: "utf8" });
  const service = (step) =>
    run([
      "-c",
      `import sys
from echomemo.config import load_config
from echomemo.modules import load_modules
from echomemo.service import EchoMemoService
c = load_config(sys.argv[1])
with EchoMemoService(c, load_modules(c)) as s:
${step}
`,
      config,
    ]).trim();
  try {
    run([
      "-m",
      "echomemo.cli",
      "init",
      "--home",
      home,
      "--env",
      "demo",
      "--profile",
      "solo",
    ]);
    const file =
      service(`    result = s.memory_write("create", node_id="J01", folder="03_Journal", title="北门收据", summary="交班凭证", keywords=["凭证"], date="2026-11-28", content="出发之前核对两次纸质凭证。\\n" * 8)
    print(s.config.memory.memory_dir / result["rel_path"])`);
    await start(config);
    const b = (name) => page.getByRole("button", { name, exact: true });
    const dialog = page.getByRole("dialog");
    const sidebar = page.locator(".right");
    const saveRoute = "**/panel/save";
    const trashRoute = "**/panel/trash";
    await page.goto(url);
    await expect(page.locator("main h1")).toHaveText("北门收据");

    await page.route(
      saveRoute,
      (route) =>
        route.fulfill({
          status: 502,
          contentType: "text/html",
          body: "<p>上游调试内容</p>",
        }),
      { times: 1 },
    );
    await b("暂停").click();
    const failed = sidebar.getByRole("alert");
    await expect(failed).toContainText("工作台服务暂未返回可用结果");
    await expect(failed).toContainText("生命周期 · 暂停");
    await expect(failed).not.toContainText("上游调试内容");
    await expect(b("编辑")).toBeVisible();
    await expect(b("活跃")).toHaveAttribute("aria-pressed", "true");
    await b("核对并重试").click();
    await expect(b("暂停")).toHaveAttribute("aria-pressed", "true");
    await expect(failed).toHaveCount(0);

    let applied = 0;
    const emptyAck = async (route) => {
      applied += 1;
      expect((await route.fetch()).ok()).toBe(true);
      await route.fulfill({ status: 200, body: "" });
    };
    await page.route(saveRoute, emptyAck);
    await b("活跃").click();
    await expect(failed).toContainText("空白或无法读取的结果");
    await expect(b("活跃")).toHaveAttribute("aria-pressed", "true");
    await b("核对并重试").click();
    await expect(failed).toHaveCount(0);
    expect(applied).toBe(1);
    await page.unroute(saveRoute, emptyAck);

    const original = readFileSync(file, "utf8");
    const body = page.getByLabel("Markdown 正文");
    await b("编辑").click();
    await page.evaluate(() => {
      const add = window.addEventListener;
      let keydownAdds = 0;
      window.addEventListener = function (type, ...args) {
        if (type === "keydown") keydownAdds += 1;
        return add.call(this, type, ...args);
      };
      window.stopCountingKeydown = () => {
        window.addEventListener = add;
        return keydownAdds;
      };
    });
    await body.fill("先看");
    await body.fill("先看凭证");
    await body.fill("先看凭证。");
    await page.setViewportSize({ width: 840, height: 800 });
    await expect(b("记忆目录")).toHaveAttribute("aria-expanded", "true");
    await page.keyboard.press("Escape");
    await expect(b("记忆目录")).toHaveAttribute("aria-expanded", "false");
    await expect(b("记忆属性")).toHaveAttribute("aria-expanded", "false");
    await expect(body).toHaveValue("先看凭证。");
    expect(await page.evaluate(() => window.stopCountingKeydown())).toBe(0);
    await page.setViewportSize({ width: 1440, height: 900 });
    await b("记忆属性").click();
    await b("保存").click();
    await expect(dialog).toContainText("缩短超过 30%");
    await b("返回编辑").click();
    await expect(body).toHaveValue("先看凭证。");
    expect(readFileSync(file, "utf8")).toBe(original);

    let release;
    const delayed = new Promise((resolve) => {
      release = resolve;
    });
    const delayedCheck = async (route) => {
      const response = await route.fetch();
      expect((await response.json()).code).toBe("journal_shrink");
      await delayed;
      await route.fulfill({ response });
    };
    await page.route(saveRoute, delayedCheck, { times: 1 });
    await body.fill("核对最新的纸质凭证。");
    const request = page.waitForRequest((req) => req.url().endsWith("/save"));
    await b("保存").click();
    await request;
    await expect(body).toBeDisabled();
    release();
    await expect(dialog).toContainText("缩短超过 30%");
    writeFileSync(file, original + "\n外部编辑补记了北门排队时间。\n");
    await expect(dialog).toContainText("原文已变化");
    await dialog.getByRole("button", { name: "核对版本" }).click();
    await expect(dialog).toContainText("外部编辑补记了北门排队时间。");
    await expect(dialog.getByLabel("合并正文")).toHaveValue(
      "核对最新的纸质凭证。",
    );
    await dialog
      .getByLabel("合并正文")
      .fill("核对最新的纸质凭证。\n北门排队时间有补记。");
    await b("继续编辑").click();
    await b("保存").click();
    await b("确认缩短并保存").click();
    await expect(page.locator(".paper")).toContainText("北门排队时间有补记。");
    expect(readFileSync(file, "utf8")).toContain("核对最新的纸质凭证。");
    await b("关闭提示").click();

    await b("整理").click();
    await b("展开概览").click();
    const progress = page.getByRole("region", { name: "整理进度" });
    await expect(progress.locator(".overviewLead dd")).toContainText("1 条");
    const beforeFinish = readFileSync(file, "utf8");
    service(`    version = s.memory_read("J01")["content_hash"]
    s.manager.dream_finish(processed={"J01": version}, guide_version=s.manager.dream_digest()["skill"]["version"])`);
    await expect(progress.locator(".overviewLead dd")).toContainText("0 条");
    await expect(progress).toContainText("今天");
    expect(readFileSync(file, "utf8")).toBe(beforeFinish);
    await b("阅读").click();
    await b("全文").click();
    await expect(b("全文")).toHaveAttribute("aria-pressed", "true");
    await b("整理").click();
    await page
      .getByRole("checkbox", { name: /北门收据/ })
      .first()
      .check();
    await b("归档").click();
    await b("预览变更").click();
    await expect(dialog.locator(".diffBadges")).toContainText("仍全文常驻");
    await b("返回修改").click();
    await dialog.getByText("同时取消常驻").click();
    const preview = page.waitForResponse((r) => r.url().endsWith("/organize"));
    await b("预览变更").click();
    expect((await (await preview).json()).preview.rows[0].effect).toContain(
      "取消常驻",
    );
    await expect(dialog.locator(".diffBadges")).toContainText("取消常驻");
    await b("确认归档").click();
    await b("阅读").click();
    await expect(b("按需")).toHaveAttribute("aria-pressed", "true");
    await expect(b("已归档")).toHaveAttribute("aria-pressed", "true");
    expect(readFileSync(file, "utf8")).toMatch(
      /pinned: (?:'false'|"false"|false)/,
    );

    const attempts = { trash: [], trash_restore: [] };
    await page.route(trashRoute, async (route) => {
      const data = route.request().postDataJSON();
      if (!data.token) return route.continue();
      const records = attempts[data.action];
      records.push(data);
      if (records.length > 1) return route.continue();
      expect((await route.fetch()).ok()).toBe(true);
      await route.abort("failed");
    });
    const result = page
      .locator(".toast")
      .getByRole("button", { name: "关闭提示" });
    await b("移入回收站").click();
    await dialog.getByLabel("原因（可选）").fill("核定唯一的原件");
    await b("确认移入回收站").click();
    await expect(dialog).toContainText("操作结果待确认");
    await expect(page.locator("main .paper")).toContainText("这篇记忆暂不可读");
    await expect(dialog.getByLabel("原因（可选）")).toHaveValue(
      "核定唯一的原件",
    );
    await b("重试并核对结果").click();
    await expect(page.locator("main")).toContainText("记忆库暂无内容");
    expect(attempts.trash).toHaveLength(2);
    expect(attempts.trash[0].request_id).toBeTruthy();
    expect(attempts.trash[1]).toEqual(attempts.trash[0]);
    await b("整理").click();
    await expect(page.getByRole("status")).toContainText("已移入回收站");
    await b("查看回收站").click();
    await expect(page.locator(".trashRow")).toHaveCount(1);
    await b("恢复这一篇").click();
    await b("确认恢复这一篇").click();
    await expect(dialog).toContainText("操作结果待确认");
    await b("重试并核对结果").click();
    await expect(page.locator("main h1")).toHaveText("北门收据");
    await expect(page.getByRole("status")).toContainText("已恢复记忆");
    expect(attempts.trash_restore).toHaveLength(2);
    expect(attempts.trash_restore[1]).toEqual(attempts.trash_restore[0]);
    expect(attempts.trash_restore[0].request_id).not.toBe(
      attempts.trash[0].request_id,
    );
    await result.click();
    await b("整理").click();
    await expect(page.getByText("回收站为空")).toBeVisible();
  } finally {
    await close();
  }
});

test("create a role and review both directions of a read-only share", async ({
  page,
}, info) => {
  test.setTimeout(90000);
  page.setDefaultTimeout(10000);
  const root = mkdtempSync(join(tmpdir(), "echo-sharing-")),
    home = join(root, "home");
  const { python, env, start, close } = await panelTest(root);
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
        "profiles",
        "--profile",
        "north",
        "--name",
        "北站助手",
      ],
      { env },
    );
    const base = join(home, "profiles", "north");
    writeFileSync(
      join(base, "Memory", "00_Topics", "field.md"),
      [
        "---",
        "id: field",
        "layer: L_topic",
        "title: 北站交接",
        "module_type: schedule",
        "date: 2020-01-01",
        "---",
        "黄铜风向标，见 [[wind|风向标细则]] 或 [[03_Journal/wind.md]]。海鸟另见 [[birds|晨间海鸟细则]]。",
        "",
        "写法示例：`[[wind|代码示例]]` 和 \\[[wind|转义示例]]。",
        "",
      ].join("\n"),
    );
    for (const [id, title] of [
      ["wind", "风向标交接"],
      ["birds", "晨间海鸟记录"],
    ]) {
      writeFileSync(
        join(base, "Memory", "03_Journal", id + ".md"),
        [
          "---",
          "id: " + id,
          "layer: L_detail",
          "title: " + title,
          "topics: [field]",
          ...(id === "birds" ? ["extends: [birds]"] : []),
          "---",
          title,
          ...(id === "birds" ? ["另见 [[未找到的潮汐表]]。"] : []),
          "",
        ].join("\n"),
      );
    }
    await start(join(base, "config.toml"));
    const entry = execFileSync(
      python,
      [
        "-m",
        "echomemo.cli",
        "panel",
        "start",
        "--config",
        join(base, "config.toml"),
      ],
      { env, encoding: "utf8" },
    ).trim();
    expect(entry).toMatch(/^Foreground service ready at /);
    await page.goto(entry.split(" ready at ")[1]);
    const btn = (name) => page.getByRole("button", { name, exact: true });
    await btn("设置").click();
    await btn("阅读").click();
    await expect(page.locator(".paper")).toContainText("北站交接");
    await test.step("open an inline reference and edit a directed relation from its source", async () => {
      const paper = page.locator(".paper");
      const article = paper.locator("article");
      const wiki = article.getByRole("link", {
        name: "风向标细则",
        exact: true,
      });
      await expect(wiki).toHaveAttribute("href", "#memory=wind");
      await expect(
        article.getByRole("link", { name: "风向标交接", exact: true }),
      ).toHaveAttribute("href", "#memory=wind");
      await expect(
        article.getByRole("link", { name: /代码示例|转义示例/ }),
      ).toHaveCount(0);
      await expect(
        page.getByRole("button", { name: "管理角色", exact: true }),
      ).toHaveCount(0);
      await btn("编辑关系").click();
      const dialog = page.getByRole("dialog", { name: "编辑关系" });
      const relation = dialog.getByLabel("关系类型");
      await expect(relation.locator("option")).toHaveText([
        "更新了",
        "补充了",
        "依据是",
        "起因是",
        "承接自",
      ]);
      await relation.selectOption("derives");
      await dialog.getByRole("searchbox").fill("风向标交接");
      await dialog
        .getByRole("button", { name: "风向标交接", exact: true })
        .click();
      await btn("应用到草稿").click();
      const source = join(base, "Memory", "00_Topics", "field.md");
      expect(readFileSync(source, "utf8")).not.toContain("derives:");
      await btn("保存").click();
      await expect(paper.locator(".relations")).toContainText("依据是");
      expect(readFileSync(source, "utf8")).toMatch(
        /derives:\s*(?:\[)?\s*-?\s*wind/,
      );
      await wiki.click();
      await expect(
        paper.getByRole("heading", { name: "风向标交接", exact: true }),
      ).toBeVisible();
      await expect(paper.locator(".relations")).toContainText("被用作依据");
      await paper
        .locator(".relations")
        .getByRole("button", { name: "北站交接", exact: true })
        .first()
        .click();
      await btn("编辑关系").click();
      await dialog
        .getByRole("button", {
          name: "移除“依据是”关系 · 风向标交接",
        })
        .click();
      await btn("应用到草稿").click();
      await btn("保存").click();
      await expect(paper.locator(".relations")).not.toContainText("依据是");
      await expect(wiki).toBeVisible();
    });
    await btn("整理").click();
    await btn("异常").click();
    await expect(page.getByText("缺少必填内容")).toBeVisible();
    await expect(page.locator(".findings").first()).toContainText("北站交接");
    const self = page
      .locator(".findings")
      .filter({ hasText: "指向自身的关系" });
    await expect(self).toContainText("晨间海鸟记录");
    const links = page
      .locator(".findings")
      .filter({ hasText: "未能定位的双链" });
    await links.locator("summary").click();
    await expect(links.getByText(/找不到.*未找到的潮汐表/)).toBeVisible();
    await page.setViewportSize({ width: 840, height: 760 });
    await expect(btn("整理")).toHaveCSS("white-space", "nowrap");
    expect(
      await page
        .locator("header")
        .evaluate((el) => el.scrollWidth <= el.clientWidth),
    ).toBe(true);
    await page.screenshot({ path: info.outputPath("inspection.png") });
    const secondaryNav = page.getByRole("group", { name: "整理页面" });
    const overview = btn("展开概览");
    const tabRow = await secondaryNav.boundingBox();
    const overviewBox = await overview.boundingBox();
    expect(
      overviewBox.y >= tabRow.y + tabRow.height ||
        overviewBox.x >= tabRow.x + tabRow.width,
    ).toBe(true);
    await page.setViewportSize({ width: 390, height: 844 });
    expect(
      await page
        .locator("header")
        .evaluate((el) => el.scrollWidth <= el.clientWidth),
    ).toBe(true);
    await expect(btn("整理指南")).toBeInViewport();
    await expect(btn("使用说明")).toBeInViewport({ ratio: 0.9 });
    await page.screenshot({ path: info.outputPath("organize-narrow.png") });
    await btn("展开概览").click();
    const cards = await page
      .locator(".dreamOverview > section")
      .evaluateAll((sections) =>
        sections.map((section) => section.getBoundingClientRect().top),
      );
    expect(cards[1]).toBeLessThan(cards[0]);
    await btn("收起概览").click();
    await page.setViewportSize({ width: 840, height: 760 });
    await page
      .locator(".findings")
      .first()
      .getByRole("button", { name: "阅读「北站交接」", exact: true })
      .click();
    await expect(page.locator("main:visible h1")).toHaveText("北站交接");
    await btn("返回异常").click();
    await expect(page.getByText("缺少必填内容")).toBeVisible();
    await btn("浏览").click();
    await page.screenshot({ path: info.outputPath("organize-split.png") });
    await page.setViewportSize({ width: 1440, height: 900 });
    await btn("召回").click();
    await expect(btn("新建角色")).toHaveCount(0);
    await expect(page.getByLabel("对你的称呼")).not.toBeVisible();
    await page.getByLabel("近期范围").fill("17");
    await btn("设置").click();
    await expect(
      page.locator(".settingsWrap:visible > section").first(),
    ).toHaveAccessibleName("角色身份");
    await expect(page.getByLabel("近期范围")).not.toBeVisible();
    await page.getByLabel("对你的称呼").fill("旅人");
    await btn("保存设置").click();
    await expect(page.getByText(/已保存，下次唤醒生效/)).toBeVisible();
    await btn("召回").click();
    await expect(page.getByLabel("近期范围")).toHaveValue("17");
    await expect(page.locator("#wakeBody")).toContainText("旅人");
    await btn("还原").click();
    await page.reload();
    await expect(page.locator(".paper")).toContainText("北站交接");
    await btn("设置").click();
    await expect(page.locator(".libraryFolder")).toContainText("记忆库位置");
    await expect(
      page.getByRole("region", { name: "删除整个角色" }),
    ).toBeVisible();
    await expect(btn("共享管理")).toBeVisible();
    await expect(page.locator(".libraryFolder code")).toHaveText(
      join(base, "Memory"),
    );
    await page.evaluate(() => {
      navigator.clipboard.writeText = async (value) => {
        window.copiedPath = value;
      };
    });
    await btn("复制路径").click();
    expect(await page.evaluate(() => window.copiedPath)).toBe(
      join(base, "Memory"),
    );
    await page
      .locator(".selection:visible")
      .evaluate((el) => (el.scrollTop = 0));
    await page.setViewportSize({ width: 1440, height: 1100 });
    await page.screenshot({ path: info.outputPath("roles.png") });
    await page.setViewportSize({ width: 1440, height: 900 });
    await btn("新建角色").click();
    await page.getByLabel("角色标识").fill("south");
    await page.locator("input[name=name]").fill("南站助手");
    await btn("创建角色").click();
    const settingsNotice = page.locator(".panelToast").getByRole("status");
    await expect(settingsNotice).toHaveText("已创建 南站助手");
    await expect(settingsNotice).toHaveCount(0, { timeout: 6500 });
    await expect(btn("切换到新角色")).toBeVisible();
    await btn("共享管理").click();
    const tabs = page.getByRole("group", { name: "设置页面" });
    await expect(
      tabs.getByRole("button", { name: "角色与记忆库" }),
    ).toBeVisible();
    await expect(
      tabs.getByRole("button", { name: "共享管理" }),
    ).toHaveAttribute("aria-pressed", "true");
    await btn("新建共享").click();
    await page.getByLabel("全选当前角色").check();
    await page.getByLabel("所有人（公开）").check();
    await page
      .getByRole("checkbox", { name: "北站交接 · field", exact: true })
      .check();
    await page
      .getByRole("checkbox", { name: "晨间海鸟记录 · birds", exact: true })
      .check();
    await page
      .getByRole("checkbox", { name: "风向标交接 · wind", exact: true })
      .check();
    await btn("预览范围").click();
    await expect(page.getByText("确认 1 项只读授权")).toBeVisible();
    await btn("确认共享").click();
    await expect(settingsNotice).toHaveText("已保存共享规则。");
    await expect(page.locator(".ledger tbody tr")).toHaveCount(1);
    await expect(page.getByRole("cell", { name: "3 条" })).toBeVisible();
    await expect(page.locator(".ledger .kindBadge")).toHaveText([
      "记忆 × 2",
      "主题 × 1",
    ]);
    await page.screenshot({ path: info.outputPath("one-share.png") });
    await btn("调整").click();
    await page
      .getByRole("checkbox", { name: "晨间海鸟记录 · birds", exact: true })
      .uncheck();
    await page
      .getByRole("checkbox", { name: "风向标交接 · wind", exact: true })
      .uncheck();
    await page.getByRole("button", { name: /^排除 ·/ }).click();
    await page
      .getByRole("checkbox", { name: "风向标交接 · wind", exact: true })
      .check();
    await page.screenshot({ path: info.outputPath("compose.png") });
    await btn("预览范围").click();
    await page
      .locator(".sharing summary")
      .filter({ hasText: "北站交接" })
      .click();
    await expect(page.locator(".shareOriginal[open] article")).toContainText(
      "黄铜风向标",
    );
    await page.screenshot({ path: info.outputPath("preview-share.png") });
    await btn("确认共享").click();
    await expect(btn("撤销")).toBeVisible();
    await page.getByLabel("全选授权").check();
    await page.screenshot({ path: info.outputPath("ledger.png") });
    await btn("查看").click();
    await expect(page.locator(".scopeDetail")).toContainText("北站交接");
    await expect(page.locator(".scopeDetail .scopeName")).toHaveText([
      "风向标交接",
      "北站交接",
      "晨间海鸟记录",
    ]);
    await expect(page.locator(".scopeDetail .kindBadge")).toHaveText([
      "记忆",
      "主题",
      "记忆",
    ]);
    const positions = await page
      .locator(".scopeDetail .scopeName")
      .evaluateAll((items) => items.map((x) => x.getBoundingClientRect().left));
    expect(new Set(positions).size).toBe(1);
    await page.screenshot({ path: info.outputPath("scope-detail.png") });
    await page
      .locator(".scopeDetail")
      .getByRole("button", { name: "阅读「风向标交接」" })
      .click();
    await expect(page.locator("main:visible h1")).toHaveText("风向标交接");
    await btn("返回共享管理").click();
    await btn("收起").click();
    await btn("深雾石板").click();
    await page.setViewportSize({ width: 1024, height: 768 });
    await page.screenshot({
      path: info.outputPath("ledger-dark.png"),
      animations: "disabled",
    });
    await page.setViewportSize({ width: 1440, height: 900 });
    await btn("宣纸青岚").click();
    await btn("调整").click();
    await expect(page.getByLabel("所有人（公开）")).toBeChecked();
    await page.getByLabel("整库，含未来记忆").check();
    await btn("预览范围").click();
    await expect(page.locator(".scopeLine")).toHaveCount(2);
    await expect(
      page.locator(".shareReview").getByText("晨间海鸟记录", { exact: true }),
    ).not.toBeVisible();
    await page.screenshot({ path: info.outputPath("whole-scope.png") });
    await btn("返回修改").click();
    await btn("取消").click();
    const select = page.getByRole("combobox", { name: "切换角色" });
    await select.selectOption({ label: "南站助手" });
    await page.getByRole("button", { name: /谁分享给我/ }).click();
    await expect(page.getByRole("cell", { name: "2 条" })).toBeVisible();
    await expect(btn("撤销")).toHaveCount(0);
    await btn("查看").click();
    await page
      .locator(".scopeDetail")
      .getByRole("button", { name: "阅读「北站交接」" })
      .click();
    await expect(page.locator("main:visible h1")).toHaveText("北站交接");
    await expect(page.locator("main:visible")).toContainText("共享只读");
    await expect(page.locator("main:visible")).toContainText("来自 北站助手");
    await expect(page.locator("main:visible .related button")).toHaveText(
      "晨间海鸟记录",
    );
    const sharedBody = page.locator("main:visible article");
    await expect(
      sharedBody.getByText("风向标细则", { exact: true }),
    ).toBeVisible();
    await expect(
      sharedBody.getByRole("link", { name: "风向标细则" }),
    ).toHaveCount(0);
    await page.screenshot({ path: info.outputPath("shared-read.png") });
    await sharedBody
      .getByRole("link", { name: "晨间海鸟细则", exact: true })
      .click();
    await expect(page.locator("main:visible h1")).toHaveText("晨间海鸟记录");
    await btn("返回").click();
    await expect(page.locator(".scopeDetail")).toBeVisible();
    await btn("召回").click();
    await btn("召回测试").click();
    await page.getByLabel("查询词").fill("晨间海鸟记录");
    await page.getByText("更多条件", { exact: true }).click();
    const source = page.getByLabel("共享来源", { exact: true });
    await expect(source.locator("option")).toHaveText([
      "所有符合范围的来源",
      "北站助手",
    ]);
    await source.selectOption({ label: "北站助手" });
    await btn("运行召回").click();
    await page.locator(".reasons summary").first().click();
    await expect(page.locator(".reasons").first()).not.toContainText(
      "模块策略",
    );
    await btn("阅读「晨间海鸟记录」").click();
    await expect(page.locator("main:visible h1")).toHaveText("晨间海鸟记录");
    await btn("返回").click();
    await expect(page.getByLabel("查询词")).toHaveValue("晨间海鸟记录");
    await btn("设置").click();
    await select.selectOption({ label: "北站助手" });
    await page.getByLabel("全选授权").check();
    await page.getByRole("button", { name: /撤销所选/ }).click();
    await expect(page.getByText("不再可见 · 2")).toBeVisible();
    await page.screenshot({ path: info.outputPath("sharing.png") });
    await btn("确认撤销").click();
    await expect(page.getByText("当前未共享", { exact: true })).toBeVisible();
    await btn("角色与记忆库").click();
    await select.selectOption({ label: "南站助手" });
    await btn("删除角色").click();
    await expect(btn("永久删除")).toBeDisabled();
    await page.getByLabel(/输入角色名/).fill("南站助手");
    await expect(btn("永久删除")).toBeEnabled();
    await page.screenshot({
      path: info.outputPath("delete.png"),
      animations: "disabled",
    });
    await btn("永久删除").click();
    await expect(btn("阅读")).toHaveAttribute("aria-current", "page");
    await expect(
      page.getByRole("status").filter({ hasText: "已删除「南站助手」" }),
    ).toBeVisible();
  } finally {
    await close();
  }
});
