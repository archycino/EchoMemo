import { relationFields, relationKeys, type RelationField } from "./data";
import type { GraphSnapshot } from "./graphData";

export type RelationKind = RelationField | "wikilink";
export type GraphRelation = [from: string, to: string, kind: RelationKind];

export const relationKinds: RelationKind[] = [...relationKeys, "wikilink"];
export const graphRelationLabels: Record<RelationKind, string> = {
  ...relationFields,
  wikilink: "文中链接",
};

export type GraphEdge = {
  from: string;
  to: string;
  relations: GraphRelation[];
  kinds: RelationKind[];
};

export type GraphEdgeModel = {
  edges: GraphEdge[];
  matchCount: number;
  visibleMatchCount: number;
};

const lineLimit = 110;

function pairKey(a: string, b: string) {
  return JSON.stringify(a < b ? [a, b] : [b, a]);
}

function selectPairs(pairs: GraphEdge[], kinds: RelationKind[]) {
  if (pairs.length <= lineLimit) return pairs;

  const byKind = kinds.map((kind) =>
    pairs.filter((pair) => pair.kinds.includes(kind)),
  );
  const used = new Set<GraphEdge>();
  const degree = new Map<string, number>();
  const count = (id: string) => degree.get(id) ?? 0;

  // Give each selected type a turn, preferring endpoints with fewer drawn lines.
  while (used.size < lineLimit) {
    for (const group of byKind) {
      let next: GraphEdge | undefined;
      let best = Infinity;
      for (const pair of group) {
        if (used.has(pair)) continue;
        const score = count(pair.from) + count(pair.to);
        if (score >= best) continue;
        best = score;
        next = pair;
        if (score === 0) break;
      }
      if (!next) continue;
      used.add(next);
      degree.set(next.from, count(next.from) + 1);
      degree.set(next.to, count(next.to) + 1);
      if (used.size === lineLimit) break;
    }
  }
  return [...used];
}

export function buildGraphEdges(
  graph: GraphSnapshot,
  relations?: GraphRelation[],
  selectedKinds: RelationKind[] = [],
): GraphEdgeModel {
  const ids = new Set(graph.nodes.map(({ id }) => id));
  const kinds = relationKinds.filter((kind) => selectedKinds.includes(kind));
  const pairs = new Map<string, GraphEdge>();
  const seen = new Set<string>();
  for (const relation of kinds.length ? (relations ?? []) : []) {
    const [from, to, kind] = relation;
    if (from === to || !ids.has(from) || !ids.has(to) || !kinds.includes(kind))
      continue;
    const entry = JSON.stringify(relation);
    if (seen.has(entry)) continue;
    seen.add(entry);

    const key = pairKey(from, to);
    const pair = pairs.get(key) ?? { from, to, relations: [], kinds: [] };
    pair.relations.push(relation);
    if (!pair.kinds.includes(kind)) pair.kinds.push(kind);
    pairs.set(key, pair);
  }

  const chosen = selectPairs([...pairs.values()], kinds);
  const base = graph.links
    .filter(([from, to]) => !pairs.has(pairKey(from, to)))
    .slice(0, lineLimit - chosen.length)
    .map(([from, to]): GraphEdge => ({ from, to, relations: [], kinds: [] }));
  return {
    edges: [...base, ...chosen],
    matchCount: pairs.size,
    visibleMatchCount: chosen.length,
  };
}
