import {
  memo,
  useCallback,
  useEffect,
  useEffectEvent,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent,
} from "react";
import { Maximize, Minus, Plus } from "lucide-react";
import {
  DEFAULT_GRAPH_VIEWPORT,
  estimateGraphLabelWidth,
  fitGraphLabel,
  GRAPH_HEIGHT,
  GRAPH_WIDTH,
  graphTopicLabelWidth,
  type GraphNode,
  type GraphSnapshot,
  type GraphViewport,
} from "./graphData";
import {
  buildGraphEdges,
  graphRelationLabels,
  relationKinds,
  type GraphEdge,
  type GraphEdgeModel,
  type GraphRelation,
} from "./graphEdges";
import "./graph.css";

const MIN_ZOOM = 0.5;
const MAX_ZOOM = 5;
const DRAG_DISTANCE = 5;

type Point = { x: number; y: number };
type Drag = {
  pointerId: number;
  start: Point;
  viewport: GraphViewport;
  moved: boolean;
};

function labelLines(title: string, width: number, twoLines: boolean) {
  const first = fitGraphLabel(title, width);
  if (!twoLines || first === title) return [first];
  const prefix = first.slice(0, -1);
  if (!prefix) return [first];
  const space = prefix.lastIndexOf(" ");
  const split = space > prefix.length / 2 ? space : prefix.length;
  return [
    prefix.slice(0, split).trimEnd(),
    fitGraphLabel(title.slice(split).trimStart(), width),
  ];
}

function TopicLabel({ lines, width }: { lines: string[]; width: number }) {
  const top = lines.length === 2 ? -46 : -32;
  return (
    <g aria-hidden="true">
      <rect
        className="graphTopicPlate"
        x={-width / 2}
        y={top}
        width={width}
        height={-top - 12}
        rx={5}
      />
      <text className="graphTopicLabel">
        {lines.map((line, index) => (
          <tspan key={index} x={0} y={top + 14 + index * 14}>
            {line}
          </tspan>
        ))}
      </text>
    </g>
  );
}

function describeRelation(
  [from, to, kind]: GraphRelation,
  nodes: Map<string, GraphNode>,
) {
  const source = nodes.get(from)?.title ?? from;
  const target = nodes.get(to)?.title ?? to;
  const action =
    kind === "wikilink" ? "的文中链接指向" : graphRelationLabels[kind];
  return `「${source}」${action}「${target}」`;
}

function insetLine(start: GraphNode, end: GraphNode, markStretch: number) {
  const dx = end.x - start.x;
  const dy = end.y - start.y;
  const distance = Math.hypot(dx / markStretch, dy) || 1;
  const inset = (node: GraphNode) =>
    Math.min(0.3, (node.topic ? 10 : 8.5) / distance);
  return {
    x1: start.x + dx * inset(start),
    y1: start.y + dy * inset(start),
    x2: end.x - dx * inset(end),
    y2: end.y - dy * inset(end),
  };
}

const GraphLayer = memo(function GraphLayer({
  graph,
  nodes,
  edges,
  relationMode,
  details,
  graphId,
  markStretch,
  active,
  onHover,
  onFocusNode,
  onBlurNode,
  onOpen,
  suppressClick,
}: {
  graph: GraphSnapshot;
  nodes: Map<string, GraphNode>;
  edges: GraphEdge[];
  relationMode: boolean;
  details: Map<string, string[]>;
  graphId: string;
  markStretch: number;
  active?: string;
  onHover: (id?: string) => void;
  onFocusNode: (node: GraphNode) => void;
  onBlurNode: () => void;
  onOpen: (id: string) => void;
  suppressClick: { current: boolean };
}) {
  const neighbors = new Set([active]);
  if (active)
    for (const { from, to, kinds } of edges) {
      if (relationMode && !kinds.length) continue;
      if (from === active) neighbors.add(to);
      if (to === active) neighbors.add(from);
    }
  const labels = useMemo(() => {
    const width = graphTopicLabelWidth(graph) / markStretch;
    return new Map(
      graph.nodes
        .filter((node) => node.topic)
        .map(({ id, title }) => {
          const lines = labelLines(title, width, markStretch >= 1.5);
          return [
            id,
            {
              lines,
              width: Math.max(...lines.map(estimateGraphLabelWidth)) + 12,
            },
          ];
        }),
    );
  }, [graph, markStretch]);
  return (
    <g
      className="graphLayer"
      data-highlight={active ? true : undefined}
      data-relations={relationMode || undefined}
    >
      {relationMode && (
        <defs>
          {[...relationKinds, "mixed"].map((kind) => (
            <marker
              id={`${graphId}-arrow-${kind}`}
              key={kind}
              data-kind={kind}
              className="graphRelationMarker"
              markerHeight={6}
              markerWidth={7}
              markerUnits="userSpaceOnUse"
              refX={7}
              refY={3}
              orient="auto-start-reverse"
            >
              <path d="M0 0 L7 3 L0 6 Z" />
            </marker>
          ))}
        </defs>
      )}
      <g aria-hidden="true">
        {edges.map(({ from, to, kinds, relations }) => {
          const start = nodes.get(from);
          const end = nodes.get(to);
          if (!start || !end) return null;
          const semantic = kinds.length > 0;
          const kind = kinds.length > 1 ? "mixed" : kinds[0];
          const marker = semantic
            ? `url(#${graphId}-arrow-${kind})`
            : undefined;
          const coordinates = semantic
            ? insetLine(start, end, markStretch)
            : { x1: start.x, y1: start.y, x2: end.x, y2: end.y };
          return (
            <line
              key={JSON.stringify([from, to])}
              className={semantic ? "graphEdge graphRelationEdge" : "graphEdge"}
              data-connected={
                (!relationMode || semantic) &&
                (active === from || active === to)
              }
              data-from={from}
              data-to={to}
              data-kind={kind}
              data-kinds={semantic ? kinds.join(" ") : undefined}
              markerStart={
                relations.some(([source]) => source === to) ? marker : undefined
              }
              markerEnd={
                relations.some(([source]) => source === from)
                  ? marker
                  : undefined
              }
              {...coordinates}
            >
              {semantic && (
                <title>
                  {relations
                    .map((relation) => describeRelation(relation, nodes))
                    .join("。")}
                </title>
              )}
            </line>
          );
        })}
      </g>
      {graph.nodes.map((node, index) => (
        <g
          key={node.id}
          className="graphNode"
          role="button"
          tabIndex={0}
          aria-label={node.title}
          aria-describedby={
            details.has(node.id) ? `${graphId}-node-${index}` : undefined
          }
          data-node-id={node.id}
          data-topic={node.topic}
          data-active={active === node.id}
          data-connected={neighbors.has(node.id)}
          transform={`translate(${node.x} ${node.y})`}
          onPointerEnter={(event) => {
            if (event.pointerType !== "touch") onHover(node.id);
          }}
          onPointerLeave={() => onHover()}
          onFocus={(event) => {
            if (event.currentTarget.matches(":focus-visible"))
              onFocusNode(node);
          }}
          onBlur={onBlurNode}
          onClick={(event) => {
            if (event.detail === 0 || !suppressClick.current) onOpen(node.id);
          }}
          onKeyDown={(event) => {
            if (event.key !== "Enter" && event.key !== " ") return;
            event.preventDefault();
            if (!event.repeat) onOpen(node.id);
          }}
        >
          {details.has(node.id) && (
            <desc id={`${graphId}-node-${index}`}>
              {details.get(node.id)?.join("。")}
            </desc>
          )}
          <circle className="graphHit" r={12} />
          <g
            transform={
              markStretch === 1 ? undefined : `scale(${markStretch} 1)`
            }
          >
            <circle className="graphHalo" r={node.topic ? 9 : 7.5} />
            {node.topic ? (
              <path className="graphMark" d="M0 -5.6 5.6 0 0 5.6 -5.6 0Z" />
            ) : (
              <circle className="graphMark" r={3.4} />
            )}
            {labels.has(node.id) && <TopicLabel {...labels.get(node.id)!} />}
          </g>
        </g>
      ))}
    </g>
  );
});

export function GraphCanvas({
  graph,
  edgeModel,
  initialViewport = DEFAULT_GRAPH_VIEWPORT,
  onViewport,
  onOpen,
}: {
  graph: GraphSnapshot;
  edgeModel?: GraphEdgeModel;
  initialViewport?: GraphViewport;
  onViewport: (viewport: GraphViewport) => void;
  onOpen: (id: string) => void;
}) {
  const graphId = useId();
  const svg = useRef<SVGSVGElement>(null);
  const drag = useRef<Drag | undefined>(undefined);
  const suppressClick = useRef(false);
  const viewportRef = useRef(initialViewport);
  const [viewport, setViewport] = useState(initialViewport);
  const [size, setSize] = useState({
    width: GRAPH_WIDTH,
    height: GRAPH_HEIGHT,
  });
  const [dragging, setDragging] = useState(false);
  const [hovered, setHovered] = useState<string>();
  const [focused, setFocused] = useState<string>();
  const nodes = useMemo(
    () => new Map(graph.nodes.map((node) => [node.id, node])),
    [graph],
  );
  const { edges, visibleMatchCount } = useMemo(
    () => edgeModel ?? buildGraphEdges(graph),
    [graph, edgeModel],
  );
  const details = useMemo(() => {
    const byNode = new Map<string, string[]>();
    for (const { relations: matches } of edges) {
      for (const match of matches) {
        const [from, to] = match;
        const description = describeRelation(match, nodes);
        for (const id of [from, to]) {
          const lines = byNode.get(id) ?? [];
          lines.push(description);
          byNode.set(id, lines);
        }
      }
    }
    return byNode;
  }, [edges, nodes]);
  const availableHeight = size.height / GRAPH_HEIGHT;
  const fitX = Math.min(size.width / GRAPH_WIDTH, availableHeight);
  // Use the available height on portrait screens and keep the glyphs round.
  const fitY = Math.min(availableHeight, Math.max(fitX, 0.84));
  const originX = (size.width - fitX * GRAPH_WIDTH) / 2;
  const originY = (size.height - fitY * GRAPH_HEIGHT) / 2;

  useLayoutEffect(() => {
    const el = svg.current;
    if (!el) return;
    const measure = () => {
      const { clientWidth: width, clientHeight: height } = el;
      if (width > 0 && height > 0) {
        setSize((old) =>
          old.width === width && old.height === height
            ? old
            : { width, height },
        );
      }
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const applyViewport = useCallback(
    (next: GraphViewport) => {
      viewportRef.current = next;
      setViewport(next);
      onViewport(next);
    },
    [onViewport],
  );

  function zoomAt(factor: number, x = size.width / 2, y = size.height / 2) {
    const before = viewportRef.current;
    const k = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, before.k * factor));
    if (k === before.k) return;
    const ratio = k / before.k;
    const anchorX = (x - originX) / fitX;
    const anchorY = (y - originY) / fitY;
    applyViewport({
      x: anchorX - (anchorX - before.x) * ratio,
      y: anchorY - (anchorY - before.y) * ratio,
      k,
    });
  }

  const wheel = useEffectEvent((event: WheelEvent) => {
    event.preventDefault();
    if (!event.deltaY || drag.current) return;
    const rect = svg.current?.getBoundingClientRect();
    if (!rect) return;
    const pixels =
      event.deltaY *
      (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? rect.height : 1);
    const step = Math.max(-0.6, Math.min(0.6, -pixels * 0.002));
    zoomAt(Math.exp(step), event.clientX - rect.left, event.clientY - rect.top);
  });
  useEffect(() => {
    const el = svg.current;
    if (!el) return;
    const handleWheel = (event: WheelEvent) => wheel(event);
    el.addEventListener("wheel", handleWheel, { passive: false });
    return () => el.removeEventListener("wheel", handleWheel);
  }, []);

  function startDrag(event: PointerEvent<SVGSVGElement>) {
    if (!event.isPrimary || event.button !== 0) return;
    suppressClick.current = false;
    drag.current = {
      pointerId: event.pointerId,
      start: { x: event.clientX, y: event.clientY },
      viewport: viewportRef.current,
      moved: false,
    };
  }

  function moveDrag(event: PointerEvent<SVGSVGElement>) {
    const current = drag.current;
    if (!current || current.pointerId !== event.pointerId) return;
    const dx = event.clientX - current.start.x;
    const dy = event.clientY - current.start.y;
    if (!current.moved) {
      if (Math.hypot(dx, dy) < DRAG_DISTANCE) return;
      current.moved = true;
      suppressClick.current = true;
      event.currentTarget.setPointerCapture(event.pointerId);
      setHovered(undefined);
      setDragging(true);
    }
    applyViewport({
      x: current.viewport.x + dx / fitX,
      y: current.viewport.y + dy / fitY,
      k: current.viewport.k,
    });
  }

  function endDrag(event: PointerEvent<SVGSVGElement>) {
    const current = drag.current;
    if (!current || current.pointerId !== event.pointerId) return;
    if (
      event.type === "lostpointercapture" &&
      event.target !== event.currentTarget
    )
      return;
    if (event.type === "pointerleave" && current.moved) return;
    const distance = Math.hypot(
      event.clientX - current.start.x,
      event.clientY - current.start.y,
    );
    suppressClick.current =
      current.moved || distance >= DRAG_DISTANCE || event.type !== "pointerup";
    drag.current = undefined;
    setDragging(false);
  }

  const project = useCallback(
    (node: GraphNode, view: GraphViewport): Point => ({
      x: originX + fitX * (view.x + node.x * view.k),
      y: originY + fitY * (view.y + node.y * view.k),
    }),
    [originX, originY, fitX, fitY],
  );

  const focusNode = useCallback(
    (node: GraphNode) => {
      setHovered(undefined);
      setFocused(node.id);
      const current = viewportRef.current;
      const { x, y } = project(node, current);
      if (x < 16 || x > size.width - 16 || y < 16 || y > size.height - 48) {
        applyViewport({
          x: current.x + (size.width / 2 - x) / fitX,
          y: current.y + (size.height / 2 - y) / fitY,
          k: current.k,
        });
      }
    },
    [project, size, fitX, fitY, applyViewport],
  );
  const blurNode = useCallback(() => setFocused(undefined), []);
  const active = dragging ? undefined : (hovered ?? focused);
  const activeNode = active ? nodes.get(active) : undefined;
  const tooltipRelations = activeNode ? details.get(activeNode.id) : undefined;
  const tooltip = activeNode ? project(activeNode, viewport) : undefined;
  const tooltipWidth = Math.min(tooltipRelations ? 355 : 310, size.width - 20);
  const tooltipHeight = tooltipRelations ? 150 : 88;
  const tooltipAbove =
    !!tooltip && tooltip.y + tooltipHeight + 18 > size.height;

  return (
    <div className="graphCanvas" data-dragging={dragging}>
      <svg
        ref={svg}
        className="graphDrawing"
        role="group"
        aria-label="记忆图谱节点"
        viewBox={`0 0 ${size.width} ${size.height}`}
        onPointerDown={startDrag}
        onPointerMove={moveDrag}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onPointerLeave={endDrag}
        onLostPointerCapture={endDrag}
      >
        <g
          className="graphWorld"
          transform={`translate(${originX + fitX * viewport.x} ${originY + fitY * viewport.y}) scale(${fitX * viewport.k} ${fitY * viewport.k})`}
        >
          <GraphLayer
            graph={graph}
            nodes={nodes}
            edges={edges}
            relationMode={visibleMatchCount > 0}
            details={details}
            graphId={graphId}
            markStretch={fitY / fitX}
            active={activeNode?.id}
            onHover={setHovered}
            onFocusNode={focusNode}
            onBlurNode={blurNode}
            onOpen={onOpen}
            suppressClick={suppressClick}
          />
        </g>
        {activeNode && tooltip && tooltipWidth > 0 && (
          <foreignObject
            aria-hidden="true"
            className="graphTooltip"
            x={Math.max(
              10,
              Math.min(
                size.width - tooltipWidth - 10,
                tooltip.x - tooltipWidth / 2,
              ),
            )}
            y={
              tooltipAbove
                ? Math.max(0, tooltip.y - tooltipHeight - 15)
                : tooltip.y + 15
            }
            width={tooltipWidth}
            height={tooltipHeight}
          >
            <div className="graphTooltipBox" data-above={tooltipAbove}>
              <div className="graphTooltipCard">
                <div className="graphTooltipTitle">{activeNode.title}</div>
                {tooltipRelations && (
                  <ul className="graphTooltipRelations">
                    {tooltipRelations.slice(0, 3).map((description, index) => (
                      <li key={index}>{description}</li>
                    ))}
                    {tooltipRelations.length > 3 && (
                      <li>另有 {tooltipRelations.length - 3} 条关系</li>
                    )}
                  </ul>
                )}
              </div>
            </div>
          </foreignObject>
        )}
      </svg>
      <div className="graphLegend" aria-label="节点图例">
        <span>
          <i aria-hidden="true" /> 主题
        </span>
        <span>
          <i aria-hidden="true" /> 记忆
        </span>
      </div>
      <div className="graphTools" role="group" aria-label="图谱视角">
        <button
          type="button"
          aria-label="缩小图谱"
          title="缩小"
          disabled={viewport.k <= MIN_ZOOM}
          onClick={() => zoomAt(1 / 1.25)}
        >
          <Minus aria-hidden="true" />
        </button>
        <button
          type="button"
          aria-label="放大图谱"
          title="放大"
          disabled={viewport.k >= MAX_ZOOM}
          onClick={() => zoomAt(1.25)}
        >
          <Plus aria-hidden="true" />
        </button>
        <button
          type="button"
          aria-label="适合窗口"
          title="适合窗口"
          onClick={() => applyViewport(DEFAULT_GRAPH_VIEWPORT)}
        >
          <Maximize aria-hidden="true" />
        </button>
      </div>
    </div>
  );
}
