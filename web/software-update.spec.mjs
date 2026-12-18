import { test, expect } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { panelTest } from "./panel-test.mjs";

test.use({ channel: process.env.ECHO_BROWSER || "chrome" });

test("source hides updates, a managed release waits for confirmation and survives restart", async ({ page }) => {
  test.setTimeout(90000);
  const home = mkdtempSync(join(tmpdir(), "echo-update-"));
  const { python, env, url, start, close } = await panelTest(home);
  try {
    execFileSync(python, ["-m", "echomemo.cli", "init", "--home", home, "--env", "demo",
      "--profile", "north", "--sample", "north"], { env });
    await start(join(home, "demo", "north", "config.toml"));
    const button = (name) => page.getByRole("button", { name, exact: true });
    const response = page.waitForResponse((res) => res.url().endsWith("/update/status"));
    await page.goto(url + "/panel/");
    await button("设置").click();
    expect(await (await response).json()).toEqual({ enabled: false });
    await expect(button("软件更新")).toHaveCount(0);

    const dot = (name) => button(name).locator(".updateDot");
    await expect(dot("设置")).toHaveCount(0);
    let checks = 0, apply = 0, status = 0, startup = 0;
    const key = "c".repeat(64);
    const candidate = { version: "0.5.10", notes: "改进查读体验", key };
    await page.route("**/panel/update/*", async (route) => {
      const request = route.request();
      expect(request.method()).toBe("POST");
      if (request.url().endsWith("check")) {
        checks++;
        if (checks === 1) return route.fulfill({ json: {} });
        if (checks === 2) return route.fulfill({
          json: { version: "0.5.10", notes: "运行环境升级", fullPackage: "请使用完整安装包。" },
        });
        return route.fulfill({ json: candidate });
      }
      if (request.url().endsWith("apply")) {
        expect(request.postDataJSON()).toEqual({ key });
        apply++;
        return route.fulfill({ json: { phase: "preparing", message: "正在下载" } });
      }
      if (!apply && ++startup === 1) {
        return route.fulfill({ json: { enabled: true, current: "0.5.9", checking: true } });
      }
      if (apply && ++status === 1) return route.abort();
      return route.fulfill({ json: apply
        ? { enabled: true, current: "0.5.10", phase: "done", message: "更新完成" }
        : { enabled: true, current: "0.5.9", candidate } });
    });
    await page.reload();
    await expect(dot("设置")).toBeVisible();
    await expect(button("设置")).toHaveAccessibleDescription("发现新版本 0.5.10");
    expect(checks).toBe(0);
    await button("设置").click();
    await expect(dot("软件更新")).toBeVisible();
    await button("软件更新").click();
    await expect(page.getByText(/当前版本 0.5.9/)).toBeVisible();
    await expect(page.getByText("改进查读体验")).toBeVisible();
    await expect(button("下载并重启")).toBeVisible();
    expect(checks).toBe(0);
    expect(apply).toBe(0);
    await button("检查更新").click();
    await expect(page.getByText("当前已是最新版本")).toBeVisible();
    await expect(dot("设置")).toHaveCount(0);
    await button("检查更新").click();
    await expect(page.getByRole("link", { name: "查看完整安装包" })).toBeVisible();
    await expect(dot("设置")).toBeVisible();
    await expect(button("下载并重启")).toHaveCount(0);
    await button("检查更新").click();
    await expect(page.getByText("改进查读体验")).toBeVisible();
    expect(apply).toBe(0);
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(button("下载并重启")).toBeVisible();
    await expect(dot("设置")).toBeInViewport();
    await expect(dot("软件更新")).toBeInViewport();
    await button("下载并重启").click();
    await expect(button("重新载入工作台")).toBeVisible({ timeout: 10000 });
    await expect(page.getByText(/当前版本 0.5.10/)).toBeVisible();
    await expect(dot("设置")).toHaveCount(0);
    await expect(dot("软件更新")).toHaveCount(0);
    expect(checks).toBe(3);
    expect(apply).toBe(1);
  } finally {
    await close();
  }
});
