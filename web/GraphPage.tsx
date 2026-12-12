import {
  Component,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Network } from "lucide-react";
import { GraphCanvas } from "./GraphCanvas";
import { GraphRelationFilter } from "./GraphRelationFilter";
import {
  buildGraph,
  DEFAULT_GRAPH_VIEWPORT,
  getGraphCache,
  saveGraphCache,
  type GraphSnapshot,
  type GraphViewport,
} from "./graphData";
import { buildGraphEdges, type GraphEdgeModel } from "./graphEdges";
import { graphRelationSample, useGraphRelations } from "./graphRelations";
import { PanelState } from "./PanelUI";
import type { View } from "./data";

type Directory = Pick<View, "nodes" | "links">;
export type GraphPageProps = {
  library: string;
  fingerprint?: string;
  directory?: Directory;
  directoryError: string;
  onOpen: (id: string) => void;
};

class GraphRenderBoundary extends Component<
  { children: ReactNode; onFailure: () => void },
  { failed: boolean }
> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch() {
    this.props.onFailure();
  }

  render() {
    return this.state.failed ? null : this.props.children;
  }
}

function GraphContent({
  graph,
  edgeModel,
  initialViewport,
  onViewport,
  onOpen,
  onReady,
}: {
  graph: GraphSnapshot;
  edgeModel?: GraphEdgeModel;
  initialViewport: GraphViewport;
  onViewport: (viewport: GraphViewport) => void;
  onOpen: (id: string) => void;
  onReady?: (graph: GraphSnapshot) => void;
}) {
  useEffect(() => {
    if (!onReady) return;
    // Let React recover from a renderer's commit error before publishing the graph.
    const timer = window.setTimeout(() => onReady(graph), 0);
    return () => window.clearTimeout(timer);
  }, [graph, onReady]);
  return graph.nodes.length ? (
    <GraphCanvas
      {...{
        graph,
        edgeModel,
        initialViewport,
        onViewport,
        onOpen,
      }}
    />
  ) : (
    <PanelState title="记忆库暂无内容" icon={Network} />
  );
}

export default function GraphPage({
  library,
  fingerprint,
  directory,
  directoryError,
  onOpen,
}: GraphPageProps) {
  const [cached] = useState(() => getGraphCache(library));
  const [graph, setGraph] = useState(cached?.graph);
  const successful = useRef(graph);
  const viewport = useRef(cached?.viewport ?? DEFAULT_GRAPH_VIEWPORT);
  const [waiting, setWaiting] = useState(true);
  const [sample, setSample] = useState<Directory>();
  const [candidate, setCandidate] = useState<GraphSnapshot>();
  const [failedGraph, setFailedGraph] = useState<GraphSnapshot>();
  const [renderFailures, setRenderFailures] = useState(0);
  const [problem, setProblem] = useState("");
  const {
    kinds,
    data: relationData,
    loading: relationsLoading,
    problem: relationProblem,
    requestRelations,
    cancelRelations,
    changeKinds,
  } = useGraphRelations(library, fingerprint);
  const showRelations = kinds.length > 0;

  const firstDirectory = waiting ? directory : undefined;
  const firstError = waiting ? directoryError : "";
  useEffect(() => {
    if (firstDirectory) {
      setWaiting(false);
      setSample(firstDirectory);
    } else if (firstError) {
      setWaiting(false);
      setProblem("当前角色的目录暂不可用。");
    }
  }, [firstDirectory, firstError]);

  const acceptGraph = useCallback(
    (next: GraphSnapshot) => {
      setCandidate(undefined);
      setFailedGraph(undefined);
      setProblem("");
      if (next !== successful.current) {
        successful.current = next;
        setGraph(next);
        saveGraphCache(library, next, viewport.current);
      }
      if (showRelations) requestRelations(next);
    },
    [library, showRelations, requestRelations],
  );

  useLayoutEffect(() => {
    if (!sample) return;
    let timer: number | undefined;
    // Give the cached graph a paint before sampling and laying out the replacement.
    const frame = window.requestAnimationFrame(() => {
      timer = window.setTimeout(() => {
        try {
          const next = buildGraph(sample, successful.current);
          if (next !== successful.current || next === failedGraph)
            setCandidate(next);
          else acceptGraph(next);
        } catch {
          setProblem("无法生成图谱。");
        } finally {
          setSample(undefined);
        }
      }, 0);
    });
    return () => {
      window.cancelAnimationFrame(frame);
      window.clearTimeout(timer);
    };
  }, [sample, failedGraph, acceptGraph]);

  useEffect(() => {
    function saveViewport() {
      if (successful.current)
        saveGraphCache(library, successful.current, viewport.current);
    }
    window.addEventListener("pagehide", saveViewport);
    return () => {
      window.removeEventListener("pagehide", saveViewport);
      saveViewport();
    };
  }, [library]);

  const onViewport = useCallback((next: GraphViewport) => {
    viewport.current = next;
  }, []);
  const running = waiting || !!sample || !!candidate;
  const displayed = candidate ?? (graph === failedGraph ? undefined : graph);
  const displayedKey = useMemo(
    () =>
      showRelations && displayed
        ? graphRelationSample(displayed).key
        : undefined,
    [displayed, showRelations],
  );
  const relations =
    relationData?.key === displayedKey ? relationData?.relations : undefined;
  const selectedKinds = relations ? kinds : undefined;
  const edgeModel = useMemo(
    () =>
      displayed && selectedKinds?.length
        ? buildGraphEdges(displayed, relations, selectedKinds)
        : undefined,
    [displayed, relations, selectedKinds],
  );

  function refresh() {
    if (running) return;
    if (directory) {
      cancelRelations();
      setProblem("");
      setSample(directory);
    } else {
      setProblem("当前角色的目录暂不可用。");
    }
  }

  return (
    <main className="graphPage" aria-label="图谱">
      <div className="graphWorkspace">
        <GraphRelationFilter
          selectedKinds={kinds}
          onChange={
            fingerprint && displayed?.nodes.length
              ? (next) => changeKinds(next, displayed)
              : undefined
          }
          matchCount={edgeModel?.matchCount}
          visibleMatchCount={edgeModel?.visibleMatchCount}
          loading={showRelations && (running || relationsLoading)}
          problem={relationProblem}
          refresh={refresh}
          refreshing={running}
          retry={!!problem && !displayed}
        />
        {displayed ? (
          <>
            {problem && (
              <p className="graphNotice" role="alert">
                {problem} 仍可使用上次的图谱。
              </p>
            )}
            <p className="sr-only" role="status">
              {running && "正在更新图谱…"}
            </p>
            <GraphRenderBoundary
              key={renderFailures}
              onFailure={() => {
                cancelRelations();
                if (candidate) setCandidate(undefined);
                else setFailedGraph(displayed);
                setProblem("无法显示图谱。");
                setRenderFailures((count) => count + 1);
              }}
            >
              <GraphContent
                graph={displayed}
                edgeModel={edgeModel}
                initialViewport={viewport.current}
                {...{ onViewport, onOpen }}
                onReady={candidate ? acceptGraph : undefined}
              />
            </GraphRenderBoundary>
          </>
        ) : problem ? (
          <PanelState title={problem} error />
        ) : (
          <PanelState title="正在生成图谱…" loading />
        )}
      </div>
    </main>
  );
}
