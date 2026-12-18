import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { panelTest } from "./panel-test.mjs";

test.use({
  channel: process.env.ECHO_BROWSER || "chrome",
  timezoneId: "Asia/Hong_Kong",
});

test("install once, then create or attach a role from the workbench", async ({
  page,
}) => {
  test.setTimeout(90000);
  const home = mkdtempSync(join(tmpdir(), "echo-profiles-"));
  const { python, env, url, start, close } = await panelTest(home);
  function init(profile, name, ...args) {
    execFileSync(
      python,
      [
        "-m",
        "echomemo.cli",
        "init",
        "--home",
        home,
        "--profile",
        profile,
        "--name",
        name,
        ...args,
      ],
      { env },
    );
  }
  try {
    init("atlas", "星图", "--identity", "我是星图。");
    init("other", "其他示例", "--env", "demo");
    init("sandbox", "开发库", "--env", "dev");
    init(
      "shawujing",
      "沙悟净（示例）",
      "--env",
      "demo",
      "--from-markdown",
      resolve("../examples/shawujing/Memory"),
    );
    await start(join(home, "profiles", "atlas", "config.toml"));
    await page.goto(url);
    const role = page.getByLabel("切换角色");
    await role.selectOption({ label: "星图" });
    await expect(page.locator(".paper")).toContainText("我是星图");
    await expect(role.locator("option")).toHaveCount(5);
    await expect(role).toContainText("其他示例");
    await expect(role).toContainText("开发库");
    await role.selectOption({ label: "沙悟净（示例）" });
    const button = (name) => page.getByRole("button", { name, exact: true });
    await button("图谱").click();
    await expect(page.locator(".graphNode")).toHaveCount(64);
    await button("设置").click();
    await page.clock.setFixedTime(new Date("2026-11-30T16:15:00Z"));
    await button("新建角色").click();
    const zone = page.getByLabel("角色时区", { exact: true });
    await expect(zone).toHaveValue("Asia/Hong_Kong");
    await expect(page.locator("#role-date")).toContainText("2026年12月1日");
    await zone.fill("UTC");
    await expect(page.locator("#role-date")).toContainText("2026年11月30日");
    await button("取消").click();
    await button("新建角色").click();
    await expect(zone).toHaveValue("Asia/Hong_Kong");
    await page.getByLabel("角色标识").fill("jade");
    await page.locator("input[name=name]").fill("青玉");
    await page.locator("input[name=user]").fill("旅人");
    const notes = join(home, "外部笔记");
    mkdirSync(notes);
    await page.getByLabel("外部笔记库").fill(notes);
    await button("创建角色").click();
    await expect(button("切换到新角色")).toBeVisible();
    expect(existsSync(join(home, "profiles", "jade", "config.toml"))).toBe(
      true,
    );
    expect(existsSync(join(home, "demo", "jade"))).toBe(false);
    await button("切换到新角色").click();
    await expect(role.locator("option:checked")).toHaveText("青玉");
    await expect(page.locator(".rolePicker")).toContainText("Asia/Hong_Kong");
    await expect(page.getByLabel("对你的称呼")).toHaveValue("旅人");
    await button("删除角色").click();
    await expect(page.locator(".deleteWarning code")).toHaveText(
      join(home, "profiles", "jade", "Memory"),
    );
    await button("取消").click();
    init("later", "后来者", "--identity", "我来自后来。");
    await page.reload();
    await expect(role.locator("option")).toHaveCount(6);
    await expect(role).not.toContainText("后来者");
    const second = await page.context().newPage();
    await second.goto(url);
    await second.getByLabel("切换角色").selectOption({ label: "星图" });
    const click = (name) =>
      second.getByRole("button", { name, exact: true }).click();
    await click("设置");
    await click("接入已有库");
    await second.getByLabel("角色库路径").fill(join(home, "profiles", "later"));
    await click("接入此库");
    await click("切换到后来者");
    await expect(
      second.getByLabel("切换角色").locator("option:checked"),
    ).toHaveText("后来者");
    await click("阅读");
    await expect(second.locator(".paper")).toContainText("我来自后来");
    await expect(role.locator("option")).toContainText(["后来者"]);
    await expect(role.locator("option:checked")).toHaveText("青玉");
    await second.close();
    await page.reload();
    await expect(role.locator("option")).toHaveCount(7);
    await role.selectOption({ label: "星图" });
    await expect(page.locator(".paper")).toContainText("我是星图");
  } finally {
    await close();
  }
});
