import { useCallback, useLayoutEffect, useState } from "react";
import { api } from "./data";
import {
  relationKinds,
  type GraphRelation,
  type RelationKind,
} from "./graphEdges";
import type { GraphSnapshot } from "./graphData";

type RelationSample = { ids: string[]; key: string };
type RelationResult = { key: string; relations: GraphRelation[] };

const preferencePrefix = "echomemo.graph-relation-preference.v1:";
const cachePrefix = "echomemo.graph-relations.v1:";
const cacheCharacterLimit = 256 * 1024;
const relationLimitPerKind = 110;
const preferences = new Map<string, RelationKind[]>();
const latest = new Map<string, { fingerprint: string; data: RelationResult }>();

function isKind(value: unknown): value is RelationKind {
  return relationKinds.some((kind) => kind === value);
}

function readKinds(library: string): RelationKind[] {
  const current = preferences.get(library);
  if (current) return current;
  try {
    const stored = JSON.parse(
      localStorage.getItem(preferencePrefix + library) ?? "null",
    );
    if (
      stored?.enabled === true &&
      Array.isArray(stored.kinds) &&
      stored.kinds.length <= relationKinds.length &&
      stored.kinds.every(isKind)
    )
      return [...new Set<RelationKind>(stored.kinds)];
  } catch {
    // Denied storage and malformed data can fall back to the current window.
  }
  return [];
}

function sampleIds(ids: string[]): RelationSample {
  const ordered = [...ids].sort();
  return { ids: ordered, key: JSON.stringify(ordered) };
}

export function graphRelationSample(graph: GraphSnapshot): RelationSample {
  return sampleIds(graph.nodes.map(({ id }) => id));
}

function validateRelations(value: unknown, ids: string[]): GraphRelation[] {
  if (
    !Array.isArray(value) ||
    value.length > relationLimitPerKind * relationKinds.length
  )
    throw new Error("Invalid graph relations");
  const members = new Set(ids);
  const seen = new Map<RelationKind, Set<string>>();
  for (const link of value) {
    if (!Array.isArray(link) || link.length !== 3)
      throw new Error("Invalid graph relation");
    const [source, target, kind] = link;
    if (
      !members.has(source) ||
      !members.has(target) ||
      source === target ||
      !isKind(kind)
    )
      throw new Error("Invalid graph relation");
    const edges = seen.get(kind) ?? new Set<string>();
    const key = JSON.stringify([source, target]);
    if (edges.size >= relationLimitPerKind || edges.has(key))
      throw new Error("Invalid graph relation");
    edges.add(key);
    seen.set(kind, edges);
  }
  return value as GraphRelation[];
}

function readCache(
  library: string,
  fingerprint: string,
): RelationResult | undefined {
  const entry = latest.get(library);
  if (entry?.fingerprint === fingerprint) return entry.data;
  try {
    const stored = localStorage.getItem(cachePrefix + library);
    if (!stored || stored.length > cacheCharacterLimit) return;
    const parsed = JSON.parse(stored);
    if (
      parsed?.fingerprint !== fingerprint ||
      !Array.isArray(parsed.ids) ||
      parsed.ids.length > 64 ||
      !parsed.ids.every((id: unknown) => typeof id === "string" && !!id) ||
      new Set(parsed.ids).size !== parsed.ids.length
    )
      return;
    const { ids, key } = sampleIds(parsed.ids);
    return { key, relations: validateRelations(parsed.relations, ids) };
  } catch {
    // A damaged or unavailable relation cache should leave the membership graph usable.
  }
}

export function useGraphRelations(library: string, fingerprint?: string) {
  const [kinds, setKinds] = useState(() => readKinds(library));
  const enabled = kinds.length > 0;
  const [data, setData] = useState(() =>
    fingerprint && enabled ? readCache(library, fingerprint) : undefined,
  );
  const [request, setRequest] = useState<RelationSample>();
  const [settled, setSettled] = useState<{
    request: RelationSample;
    problem: string;
  }>();

  const requestRelations = useCallback((graph: GraphSnapshot) => {
    const next = graph.nodes.length ? graphRelationSample(graph) : undefined;
    setRequest((previous) => (previous?.key === next?.key ? previous : next));
  }, []);
  const cancelRelations = useCallback(() => setRequest(undefined), []);

  useLayoutEffect(() => {
    if (!fingerprint || !enabled || !request) return;
    const controller = new AbortController();
    const activeRequest = request;
    const { ids, key } = activeRequest;
    const target = { library, fingerprint, ids };
    async function load() {
      try {
        const response = await api<{ relations?: unknown }>(
          "graph-relations",
          target,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        const relations = validateRelations(response.relations, ids);
        const data = { key, relations };
        latest.set(library, { fingerprint: target.fingerprint, data });
        try {
          const stored = JSON.stringify({
            fingerprint: target.fingerprint,
            ids,
            relations,
          });
          if (stored.length <= cacheCharacterLimit)
            localStorage.setItem(cachePrefix + library, stored);
        } catch {
          // Keep the successful relations available in the current window.
        }
        setData(data);
        setSettled({ request: activeRequest, problem: "" });
      } catch {
        if (!controller.signal.aborted)
          setSettled({
            request: activeRequest,
            problem: "无法更新关系，可刷新重试。",
          });
      }
    }
    function loadWhenVisible() {
      if (document.visibilityState !== "visible") return;
      document.removeEventListener("visibilitychange", loadWhenVisible);
      void load();
    }
    document.addEventListener("visibilitychange", loadWhenVisible);
    loadWhenVisible();
    return () => {
      document.removeEventListener("visibilitychange", loadWhenVisible);
      controller.abort();
    };
  }, [library, fingerprint, enabled, request]);

  function changeKinds(next: RelationKind[], graph: GraphSnapshot) {
    setKinds(next);
    preferences.set(library, next);
    try {
      localStorage.setItem(
        preferencePrefix + library,
        JSON.stringify({ enabled: next.length > 0, kinds: next }),
      );
    } catch {
      // The current window can still change and remember its filters.
    }
    if (!next.length) {
      cancelRelations();
    } else if (!enabled && fingerprint) {
      const sample = graphRelationSample(graph);
      const matching = data?.key === sample.key;
      if (!matching) setData(readCache(library, fingerprint));
      if (!matching || settled?.request.key !== sample.key || settled.problem)
        setRequest(sample);
    }
  }

  const current = settled?.request === request ? settled : undefined;
  return {
    kinds,
    data,
    loading: !!request && !current,
    problem: current?.problem ?? "",
    requestRelations,
    cancelRelations,
    changeKinds,
  };
}
