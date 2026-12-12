import type { View } from "./data";

type GraphItem = { id: string; title: string; topic: boolean };
type Point = { x: number; y: number };
type Caption = Point & { halfWidth: number };
type Membership = [topicId: string, memoryId: string];
export type GraphNode = GraphItem & Point;
export type GraphSnapshot = { nodes: GraphNode[]; links: Membership[] };
export type GraphViewport = Point & { k: number };
export type GraphCache = { graph: GraphSnapshot; viewport: GraphViewport };

export const GRAPH_WIDTH = 1000;
export const GRAPH_HEIGHT = 650;
export const DEFAULT_GRAPH_VIEWPORT: GraphViewport = { x: 0, y: 0, k: 1 };

const nodeLimit = 64;
const linkLimit = 110;
const largeDirectoryTopicLimit = 24;
const rowScanLimit = 1024;
const linkScanLimit = 4096;
const titleLimit = 96;

function sample({ nodes, links }: Pick<View, "nodes" | "links">) {
  const rows = new Map(
    nodes.slice(0, rowScanLimit).map((node) => [node.id, node]),
  );
  const topicLimit =
    nodes.length <= nodeLimit ? nodeLimit : largeDirectoryTopicLimit;
  const topics = new Map<string, string[]>();
  for (const row of rows.values()) {
    if (row.layer !== "L_topic") continue;
    topics.set(row.id, []);
    if (topics.size === topicLimit) break;
  }

  const memberships: Membership[] = [];
  const seen = new Set<string>();
  if (topics.size > 0 && topics.size < rows.size) {
    const end = Math.min(links.length, linkScanLimit);
    for (let i = 0; i < end; i++) {
      const [child, topic] = links[i];
      const members = topics.get(topic);
      const row = rows.get(child);
      if (!members || !row || row.layer === "L_topic") continue;
      const key = JSON.stringify([topic, child]);
      if (seen.has(key)) continue;
      seen.add(key);
      members.push(child);
      memberships.push([topic, child]);
    }
  }

  const chosen = new Set(topics.keys());
  if (nodes.length > nodeLimit) {
    const groups = [...topics.values()]
      .filter((members) => members.length > 0)
      .map((members) => ({ members, next: 0 }));
    // Give each topic a turn at adding a new member in directory link order.
    let added = true;
    while (added && chosen.size < nodeLimit) {
      added = false;
      for (const group of groups) {
        while (group.next < group.members.length) {
          const child = group.members[group.next++];
          if (chosen.has(child)) continue;
          chosen.add(child);
          added = true;
          break;
        }
        if (chosen.size === nodeLimit) break;
      }
    }
  }
  for (const row of rows.values()) {
    if (chosen.size === nodeLimit) break;
    if (row.layer !== "L_topic") chosen.add(row.id);
  }

  const items: GraphItem[] = [];
  for (const id of chosen) {
    const row = rows.get(id)!;
    const title = row.title || id;
    items.push({
      id,
      title:
        title.length <= titleLimit
          ? title
          : title.slice(0, titleLimit - 1).replace(/[\uD800-\uDBFF]$/, "") +
            "…",
      topic: topics.has(id),
    });
  }

  const included = memberships.filter(([, child]) => chosen.has(child));
  if (included.length <= linkLimit) return { items, links: included };

  // Keep the first shown membership of each selected memory before adding extra lines.
  const first: Membership[] = [];
  const extra: Membership[] = [];
  const connected = new Set<string>();
  for (const link of included) {
    (connected.has(link[1]) ? extra : first).push(link);
    connected.add(link[1]);
  }
  return {
    items,
    links: [...first, ...extra.slice(0, linkLimit - first.length)],
  };
}

function sameSelection(
  items: GraphItem[],
  links: Membership[],
  graph: GraphSnapshot,
) {
  if (
    items.length !== graph.nodes.length ||
    links.length !== graph.links.length
  )
    return false;

  const previous = new Map(graph.nodes.map((node) => [node.id, node]));
  const previousLinks = new Set(
    graph.links.map((link) => JSON.stringify(link)),
  );
  return (
    items.every((item) => {
      const node = previous.get(item.id);
      return node?.title === item.title && node.topic === item.topic;
    }) && links.every((link) => previousLinks.has(JSON.stringify(link)))
  );
}

function gridColumns(count: number) {
  return Math.max(1, Math.round(Math.sqrt(count * 1.2)));
}

function labelWidth(columns: number) {
  return Math.min(176, 940 / columns - 34);
}

export function graphTopicLabelWidth(graph: GraphSnapshot) {
  const topicCount = graph.nodes.filter((node) => node.topic).length;
  const attached = new Set(graph.links.map(([, child]) => child));
  const hasLoose = graph.nodes.some(
    (node) => !node.topic && !attached.has(node.id),
  );
  return labelWidth(gridColumns(topicCount + Number(hasLoose)));
}

function characterWidth(character: string) {
  if (character.charCodeAt(0) > 127) return 13;
  return /[MW@%]/.test(character) ? 12 : 7;
}

export function estimateGraphLabelWidth(title: string) {
  return Array.from(title).reduce(
    (sum, character) => sum + characterWidth(character),
    0,
  );
}

export function fitGraphLabel(title: string, width: number) {
  if (estimateGraphLabelWidth(title) <= width) return title;

  let remaining = width - characterWidth("…");
  let label = "";
  for (const character of title) {
    remaining -= characterWidth(character);
    if (remaining < 0) break;
    label += character;
  }
  return label + "…";
}

function phase(id: string) {
  let value = 2166136261;
  for (let i = 0; i < id.length; i++)
    value = Math.imul(value ^ id.charCodeAt(i), 16777619);
  return ((value >>> 0) / 4294967296) * 2 * Math.PI;
}

function squareDistance(a: Point, b: Point) {
  return (a.x - b.x) ** 2 + (a.y - b.y) ** 2;
}

function bringTopicsTogether(
  centers: Point[],
  topics: string[],
  owner: Map<string, string>,
  links: Membership[],
) {
  const index = new Map(topics.map((id, i) => [id, i]));
  const neighbors = topics.map(() => new Map<number, number>());
  for (const [topic, child] of links) {
    const primary = owner.get(child);
    if (primary === undefined || primary === topic) continue;
    const a = index.get(primary)!;
    const b = index.get(topic)!;
    neighbors[a].set(b, (neighbors[a].get(b) ?? 0) + 1);
    neighbors[b].set(a, (neighbors[b].get(a) ?? 0) + 1);
  }
  if (neighbors.every((values) => values.size === 0)) return;

  // Two passes of swaps shorten lines across topic clusters without moving the slots.
  const moveCost = (from: number, to: number) => {
    let change = 0;
    for (const [other, count] of neighbors[from]) {
      if (other !== to)
        change +=
          count *
          (squareDistance(centers[to], centers[other]) -
            squareDistance(centers[from], centers[other]));
    }
    return change;
  };
  for (let pass = 0; pass < 2; pass++) {
    for (let a = 0; a < topics.length; a++) {
      let best = a;
      let change = 0;
      for (let b = a + 1; b < topics.length; b++) {
        const swap = moveCost(a, b) + moveCost(b, a);
        if (swap < change) {
          best = b;
          change = swap;
        }
      }
      if (best !== a) [centers[a], centers[best]] = [centers[best], centers[a]];
    }
  }
}

function scatter(
  center: Point,
  members: GraphItem[],
  cellWidth: number,
  cellHeight: number,
  used: Point[],
  captions: Caption[],
  topic?: GraphItem,
): GraphNode[] {
  if (members.length === 0) return [];
  if (!used.length && members.length === 1)
    return [{ ...members[0], ...center }];

  const count = 22 + 5 * members.length;
  const spread = 28 + 18 * Math.sqrt(members.length);
  const width = Math.min(spread, cellWidth / 2 - 8);
  const height = Math.min(spread, cellHeight / 2 - 8);
  const start = phase(topic?.id ?? members[0].id);
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));
  const candidates = Array.from({ length: count }, (_, i) => {
    const angle = start + i * goldenAngle;
    const radius = Math.sqrt((i + 1) / count);
    return {
      x: center.x + width * radius * Math.cos(angle),
      y: center.y + height * radius * Math.sin(angle),
    };
  }).filter(
    ({ x, y }) =>
      x >= 18 && x <= GRAPH_WIDTH - 18 && y >= 18 && y <= GRAPH_HEIGHT - 18,
  );
  return members.map((member) => {
    let position = center;
    let clearance = -1;
    for (const point of candidates) {
      let gap = Infinity;
      for (const other of used)
        gap = Math.min(gap, squareDistance(point, other));
      // Captions sit above the topic point. Keep node hit areas clear of them too.
      for (const caption of captions) {
        const dx = Math.max(
          0,
          Math.abs(point.x - caption.x) - caption.halfWidth,
        );
        const dy = Math.max(
          0,
          caption.y - 36 - point.y,
          point.y - caption.y + 14,
        );
        gap = Math.min(gap, (Math.max(dx, dy) + 13) ** 2);
      }
      if (gap > clearance) {
        clearance = gap;
        position = point;
      }
      if (clearance >= 26 ** 2) break;
    }
    used.push(position);
    return { ...member, ...position };
  });
}

function layout(items: GraphItem[], links: Membership[]): GraphNode[] {
  const clusters = new Map<
    string,
    { topic?: GraphItem; members: GraphItem[] }
  >();
  const owner = new Map<string, string>();
  for (const [topic, child] of links)
    if (!owner.has(child)) owner.set(child, topic);
  for (const item of items)
    if (item.topic) clusters.set(item.id, { topic: item, members: [] });
  const loose: GraphItem[] = [];
  for (const item of items) {
    if (!item.topic) {
      const cluster = clusters.get(owner.get(item.id) ?? "");
      (cluster?.members ?? loose).push(item);
    }
  }

  const groups = [...clusters.values()];
  if (loose.length) groups.push({ members: loose });
  const columns = gridColumns(groups.length);
  const rows = Math.max(1, Math.ceil(groups.length / columns));
  const cellWidth = Math.min(350, 940 / columns);
  const cellHeight = Math.min(245, 566 / rows);
  const captionWidth = labelWidth(columns);
  const centers = groups.map((_, index) => {
    const row = Math.floor(index / columns);
    const column = index % columns;
    const rowLength = Math.min(columns, groups.length - row * columns);
    const stagger = groups.length > 2 ? Math.min(36, cellWidth * 0.14) : 0;
    const wave = groups.length > 1 ? Math.min(40, cellHeight * 0.28) : 0;
    return {
      x:
        (GRAPH_WIDTH - rowLength * cellWidth) / 2 +
        (column + 0.5) * cellWidth +
        stagger *
          (row % 2 ? 1 : -1) *
          Math.cos((column - (rowLength - 1) / 2) / 2),
      y:
        (GRAPH_HEIGHT - rows * cellHeight) / 2 +
        (row + 0.5) * cellHeight +
        wave * Math.sin(index * 2.4 + 1.8),
    };
  });
  bringTopicsTogether(centers, [...clusters.keys()], owner, links);

  const used = centers.slice(0, clusters.size);
  const captions = groups.slice(0, clusters.size).map(({ topic }, index) => ({
    ...centers[index],
    halfWidth:
      Array.from(fitGraphLabel(topic!.title, captionWidth)).reduce(
        (sum, char) => sum + characterWidth(char),
        0,
      ) / 2,
  }));
  return groups
    .flatMap(({ topic, members }, index) => {
      const center = centers[index];
      const placed = scatter(
        center,
        members,
        cellWidth,
        cellHeight,
        used,
        captions,
        topic,
      );
      return topic ? [{ ...topic, ...center }, ...placed] : placed;
    })
    .map((node) => ({
      ...node,
      x: Math.round(node.x * 10) / 10,
      y: Math.round(node.y * 10) / 10,
    }));
}

export function buildGraph(
  view: Pick<View, "nodes" | "links">,
  previous?: GraphSnapshot,
): GraphSnapshot {
  const { items, links } = sample(view);
  if (previous && sameSelection(items, links, previous)) return previous;
  return { nodes: layout(items, links), links };
}

const cacheVersion = 1;
const cachePrefix = `echomemo.graph.v${cacheVersion}:`;
const cacheCharacterLimit = 256 * 1024;
const latest = new Map<string, { value: GraphCache; volatile: boolean }>();

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isBetween(value: unknown, min: number, max: number): value is number {
  return typeof value === "number" && value >= min && value <= max;
}

function isGraphCache(
  cache: unknown,
): cache is GraphCache & { version: number } {
  if (!isRecord(cache) || cache.version !== cacheVersion) return false;
  const { graph, viewport } = cache;
  if (
    !isRecord(viewport) ||
    !isBetween(viewport.x, -100000, 100000) ||
    !isBetween(viewport.y, -100000, 100000) ||
    !isBetween(viewport.k, 0.1, 10) ||
    !isRecord(graph) ||
    !Array.isArray(graph.nodes) ||
    graph.nodes.length > nodeLimit ||
    !Array.isArray(graph.links) ||
    graph.links.length > linkLimit
  )
    return false;

  const ids = new Map<string, boolean>();
  for (const node of graph.nodes) {
    if (
      !isRecord(node) ||
      typeof node.id !== "string" ||
      !node.id ||
      ids.has(node.id) ||
      typeof node.title !== "string" ||
      node.title.length > titleLimit ||
      typeof node.topic !== "boolean" ||
      !isBetween(node.x, 0, GRAPH_WIDTH) ||
      !isBetween(node.y, 0, GRAPH_HEIGHT)
    )
      return false;
    ids.set(node.id, node.topic);
  }
  const links = new Set<string>();
  for (const link of graph.links) {
    if (
      !Array.isArray(link) ||
      link.length !== 2 ||
      ids.get(link[0]) !== true ||
      ids.get(link[1]) !== false
    )
      return false;
    const key = JSON.stringify(link);
    if (links.has(key)) return false;
    links.add(key);
  }
  return true;
}

export function getGraphCache(library: string): GraphCache | undefined {
  const cached = latest.get(library);
  if (cached?.volatile) return cached.value;
  try {
    const stored = localStorage.getItem(cachePrefix + library);
    if (stored && stored.length <= cacheCharacterLimit) {
      const parsed: unknown = JSON.parse(stored);
      if (isGraphCache(parsed)) {
        const value = { graph: parsed.graph, viewport: parsed.viewport };
        latest.set(library, { value, volatile: false });
        return value;
      }
    }
  } catch {
    // Denied storage and malformed data can both fall back to the live window.
  }
  return cached?.value;
}

export function saveGraphCache(
  library: string,
  graph: GraphSnapshot,
  viewport: GraphViewport,
) {
  const saved = latest.get(library)?.value;
  if (
    saved?.graph === graph &&
    saved.viewport.x === viewport.x &&
    saved.viewport.y === viewport.y &&
    saved.viewport.k === viewport.k
  )
    return;

  const value = { graph, viewport: { ...viewport } };
  const entry = { value, volatile: true };
  latest.set(library, entry);
  try {
    const stored = JSON.stringify({ version: cacheVersion, ...value });
    if (stored.length <= cacheCharacterLimit) {
      localStorage.setItem(cachePrefix + library, stored);
      entry.volatile = false;
    }
  } catch {
    // Keep the newly completed graph usable in this window.
  }
}
