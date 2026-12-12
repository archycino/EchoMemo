import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { panelTest } from "./panel-test.mjs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

test.use({ channel: process.env.ECHO_BROWSER || "chrome" });

test("filter real relationships locally and keep each role's last successful graph", async ({
  page,
}, info) => {
  test.setTimeout(120000);
  const home = mkdtempSync(join(tmpdir(), "echo-graph-relations-"));
  const { python, env, url: origin, start, close } = await panelTest(home);
  try {
    // Identical Markdown gives both independent libraries exactly the same node IDs.
    for (const role of ["first", "second"]) {
      execFileSync(
        python,
        [
          "-m",
          "echomemo.cli",
          "init",
          "--from-markdown",
          resolve("../examples/shawujing/Memory"),
          "--home",
          home,
          "--env",
          "demo",
          "--profile",
          role,
          "--name",
          role,
        ],
        { env },
      );
    }
    const config = (role) => join(home, "demo", role, "config.toml");
    await start(config("first"), config("second"));
    let requests = 0;
    const external = [];
    page.on("request", (r) => {
      if (r.url().endsWith("/panel/graph-relations")) requests++;
      if (!r.url().startsWith(origin + "/")) external.push(r.url());
    });
    await page.goto(origin);
    const role = page.getByLabel("切换角色");
    await role.selectOption({ label: "first" });
    const button = (name) => page.getByRole("button", { name, exact: true });
    const graph = page.getByRole("main", { name: "图谱" });
    const filters = graph.getByRole("group", { name: "关系筛选" });
    const filter = (name) => filters.getByRole("button", { name, exact: true });
    const edges = graph.locator(".graphRelationEdge");
    const positions = () =>
      graph
        .locator(".graphNode")
        .evaluateAll((nodes) =>
          nodes.map((n) => [n.dataset.nodeId, n.getAttribute("transform")]),
        );
    await button("图谱").click();
    await expect(graph.locator(".graphNode")).toHaveCount(64);
    await expect(edges).toHaveCount(0);
    await expect(filters.getByRole("button")).toHaveCount(6);
    await expect(filters.getByRole("checkbox")).toHaveCount(0);
    await expect(filters.getByRole("button", { pressed: true })).toHaveCount(0);
    await expect(button("加载关系")).toHaveCount(0);
    await expect(button("关闭关系")).toHaveCount(0);
    await expect(
      graph.getByRole("heading", { name: "图谱", exact: true }),
    ).toHaveCount(0);
    await expect(
      graph
        .locator(".graphRelationFilter")
        .getByRole("button", { name: "刷新", exact: true }),
    ).toBeVisible();
    expect(requests).toBe(0);
    await filter("更新了").press("Space");
    await expect(edges).toHaveCount(5);
    await expect(filter("更新了")).toHaveAttribute("aria-pressed", "true");
    const initial = await positions();
    await filter("补充了").click();
    await expect(edges).toHaveCount(12);
    await filter("文中链接").click();
    expect(await graph.locator(".graphEdge").count()).toBeLessThanOrEqual(110);
    // Some pairs have a wikilink in one direction and a typed edge going back.
    await expect(
      graph.locator(".graphRelationEdge[marker-start][marker-end]").first(),
    ).toBeAttached();
    await filter("文中链接").click();
    await filter("更新了").click();
    await filter("补充了").click();
    await expect(edges).toHaveCount(0);
    await expect(graph.locator(".graphEdge")).toHaveCount(107);
    await filter("更新了").click();
    await expect(edges).toHaveCount(5);
    expect(await positions()).toEqual(initial);
    // A normal directory poll must leave the active relation snapshot untouched.
    await page.waitForResponse(
      (r) => r.url().endsWith("/panel/view") && r.ok(),
    );
    expect(requests).toBe(1);
    const newRule = "宿营值夜与借宿安防新规";
    const oldRule = "宿营值夜与拴马旧规";
    await expect(
      edges
        .locator("title")
        .filter({ hasText: new RegExp(newRule + ".*更新了.*" + oldRule) }),
    ).toHaveCount(1);
    await button(newRule).click();
    await expect(page.locator(".paper h1")).toHaveText(newRule);
    await button("返回图谱").click();
    await expect(edges).toHaveCount(5);
    await expect.poll(() => requests).toBe(2);
    await role.selectOption({ label: "second" });
    await expect(filter("更新了")).toHaveAttribute("aria-pressed", "false");
    await expect(edges).toHaveCount(0);
    expect(requests).toBe(2);
    // A failed replacement for the first role must leave its old lines clickable.
    let release;
    const delayed = new Promise((resolve) => {
      release = resolve;
    });
    await page.route("**/panel/graph-relations", async (route) => {
      await delayed;
      await route.fulfill({ status: 503, json: {} });
    });
    await role.selectOption({ label: "first" });
    try {
      await expect.poll(() => requests).toBe(3);
      await expect(edges).toHaveCount(5);
      await expect(button(newRule)).toBeEnabled();
    } finally {
      release();
    }
    await expect(graph.getByRole("alert")).toBeVisible();
    expect(requests).toBe(3);
    await page.unroute("**/panel/graph-relations");
    await button("刷新").click();
    await expect(graph.getByRole("alert")).toHaveCount(0);
    await expect(edges).toHaveCount(5);
    await expect.poll(() => requests).toBe(4);
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(filter("文中链接")).toBeInViewport();
    await page.screenshot({ path: info.outputPath("filter-narrow.png") });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.screenshot({ path: info.outputPath("filter-desktop.png") });
    await filter("更新了").click();
    await button("阅读").click();
    await button("图谱").click();
    await expect(filter("更新了")).toHaveAttribute("aria-pressed", "false");
    await expect(graph.locator(".graphEdge")).toHaveCount(107);
    expect(requests).toBe(4);
    expect(external).toEqual([]);
  } finally {
    await close();
  }
});
