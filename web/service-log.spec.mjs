import { test, expect } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { appendFileSync, mkdtempSync, readFileSync } from "node:fs";
import { panelTest } from "./panel-test.mjs";
import { tmpdir } from "node:os";
import { join } from "node:path";

test.use({ channel: process.env.ECHO_BROWSER || "chrome" });

test("view and export managed service diagnostics on demand", async ({
  page,
}, info) => {
  test.setTimeout(60000);
  const home = mkdtempSync(join(tmpdir(), "echo-service-log-"));
  const { python, env, url, close } = await panelTest(home);
  const cli = (...args) =>
    execFileSync(python, ["-m", "echomemo.cli", ...args], { env });
  const config = join(home, "demo", "north", "config.toml");
  const service = (action) => cli("panel", action, "--config", config);
  try {
    cli(
      "init",
      "--home",
      home,
      "--env",
      "demo",
      "--profile",
      "north",
      "--sample",
      "north",
    );
    service("start");
    service("restart");
    const logPath = service("logs").toString("utf8").split(/\r?\n/, 1)[0];
    const timestamp = new Date().toISOString().replace(/\.\d{3}Z$/, "+00:00");
    appendFileSync(
      logPath,
      `${timestamp} WARNING Restarting after an unexpected exit.\n` +
        `${timestamp} ERROR   Unexpected failure in view (OperationalError at echomemo.panel.view:455).\n`,
    );

    const logRequests = [];
    const logAssets = [];
    page.on("request", (request) => {
      if (request.url().endsWith("/panel/service-log"))
        logRequests.push(request.postDataJSON());
      if (request.url().includes("/assets/ServiceLog-"))
        logAssets.push(request.url());
    });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(url + "/panel/");
    const button = (name) => page.getByRole("button", { name, exact: true });
    await button("设置").click();
    const tabs = page.getByRole("group", { name: "设置页面" });
    await expect(tabs.getByRole("button")).toHaveText([
      "角色与记忆库",
      "共享管理",
      "后台日志",
    ]);
    expect(logRequests).toEqual([]);
    expect(logAssets).toEqual([]);

    await button("后台日志").click();
    const preview = page.locator(".serviceLog pre");
    await expect(preview).toContainText("EchoMemo stopped.");
    const levels = preview.locator("span[data-level]");
    await expect(levels).toHaveText([
      "INFO",
      "INFO",
      "INFO",
      "WARNING",
      "ERROR",
    ]);
    const colors = () =>
      levels.evaluateAll(
        (items) =>
          new Set(items.map((item) => getComputedStyle(item).color)).size,
      );
    expect(await colors()).toBe(3);
    const visibleLog = await preview.textContent();
    expect(visibleLog.match(/starting \(PID/g)).toHaveLength(2);
    expect(logRequests).toEqual([{ export: false }]);
    await page.screenshot({ path: info.outputPath("service-log-desktop.png") });

    await page.setViewportSize({ width: 320, height: 800 });
    await expect(
      tabs.getByRole("button", { name: "后台日志" }),
    ).toBeInViewport();
    expect(
      await tabs
        .getByRole("button")
        .evaluateAll(
          (buttons) => new Set(buttons.map((item) => item.offsetTop)).size,
        ),
    ).toBe(1);
    await expect(button("导出日志")).toBeInViewport();
    expect(
      await page
        .locator(".settingsPage")
        .evaluate((el) => el.scrollWidth <= el.clientWidth),
    ).toBe(true);
    await page
      .getByRole("combobox", { name: "配色主题" })
      .selectOption("obsidian");
    expect(await colors()).toBe(3);
    await page.screenshot({
      path: info.outputPath("service-log-narrow.png"),
      animations: "disabled",
    });

    await page.clock.install();
    await page.clock.fastForward(30000);
    expect(logRequests).toEqual([{ export: false }]);
    await button("刷新").click();
    await expect(preview).toContainText("EchoMemo stopped.");
    await expect(button("导出日志")).toBeEnabled();
    expect(logRequests).toHaveLength(2);

    const downloadEvent = page.waitForEvent("download");
    await button("导出日志").click();
    const download = await downloadEvent;
    expect(download.suggestedFilename()).toMatch(/^EchoMemo-service-.*\.log$/);
    expect(readFileSync(await download.path(), "utf8").trimEnd()).toBe(
      visibleLog,
    );
    expect(logRequests.map((body) => body.export)).toEqual([
      false,
      false,
      true,
    ]);

    await page.route("**/panel/service-log", (route) => route.abort());
    await button("刷新").click();
    await expect(page.getByRole("alert")).toContainText("无法连接后台");
    await expect(preview).toHaveText(visibleLog);
    await expect(button("刷新")).toBeEnabled();
    await page.unroute("**/panel/service-log");
    await button("刷新").click();
    await expect(page.getByRole("alert")).toHaveCount(0);
    await expect(button("导出日志")).toBeEnabled();
    await button("角色与记忆库").click();
    await page.clock.fastForward(30000);
    expect(logRequests).toHaveLength(5);
  } finally {
    try {
      service("stop");
    } finally {
      await close();
    }
  }
});
