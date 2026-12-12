import { ListFilter, RefreshCw } from "lucide-react";
import {
  graphRelationLabels,
  relationKinds,
  type RelationKind,
} from "./graphEdges";

export function GraphRelationFilter({
  selectedKinds,
  onChange,
  matchCount,
  visibleMatchCount = matchCount,
  loading,
  problem,
  refresh,
  refreshing,
  retry,
}: {
  selectedKinds: RelationKind[];
  onChange?: (kinds: RelationKind[]) => void;
  matchCount?: number;
  visibleMatchCount?: number;
  loading: boolean;
  problem: string;
  refresh: () => void;
  refreshing: boolean;
  retry: boolean;
}) {
  let status = "";
  if (loading) status = "正在加载关系…";
  else if (matchCount === 0) status = "当前图中无匹配关系";
  else if (matchCount !== undefined) {
    status =
      matchCount === visibleMatchCount
        ? `${matchCount} 条关系连线`
        : `显示 ${visibleMatchCount} / ${matchCount} 条连线`;
  }

  return (
    <div className="graphRelationFilter">
      {onChange && (
        <>
          <span className="graphFilterLabel" aria-hidden="true">
            <ListFilter /> 关系筛选
          </span>
          <div
            className="graphRelationOptions"
            role="group"
            aria-label="关系筛选"
          >
            {relationKinds.map((kind) => {
              const selected = selectedKinds.includes(kind);
              return (
                <button
                  type="button"
                  className="graphRelationOption"
                  key={kind}
                  data-kind={kind}
                  aria-pressed={selected}
                  onClick={() =>
                    onChange(
                      selected
                        ? selectedKinds.filter((value) => value !== kind)
                        : [...selectedKinds, kind],
                    )
                  }
                >
                  {graphRelationLabels[kind]}
                </button>
              );
            })}
          </div>
        </>
      )}
      <div className="graphFilterMeta">
        {problem || status ? (
          <p
            className="graphRelationStatus"
            role={problem ? "alert" : "status"}
          >
            {problem || status}
          </p>
        ) : null}
        <button
          type="button"
          className="panelButton graphRefresh"
          title={retry ? "重试" : "刷新图谱"}
          aria-label={retry ? "重试" : "刷新"}
          data-retry={retry}
          disabled={refreshing}
          onClick={refresh}
        >
          <RefreshCw aria-hidden="true" />
          <span>{retry ? "重试" : "刷新"}</span>
        </button>
      </div>
    </div>
  );
}
