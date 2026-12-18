import { useEffect, useRef, useState } from "react";
import {
  BookOpen,
  Compass,
  Download,
  FolderKanban,
  GitCompare,
  HardDrive,
  Layers,
  ListTree,
  Network,
  Plug,
  Radar,
  ScanSearch,
  ScrollText,
  Settings,
  Share2,
  SlidersHorizontal,
  Sunrise,
  Trash2,
  UserRound,
  Users,
} from "lucide-react";
import "./userGuide.css";

const navItems = [
  ["guide-start", "快速上手", Compass],
  ["guide-memory", "记忆概念与设置", Layers],
  ["guide-recall", "唤醒与召回", Radar],
  ["guide-organize", "整理、审查与恢复", FolderKanban],
  ["guide-roles", "角色、共享与备份", Users],
  ["guide-recommended", "推荐配置", SlidersHorizontal],
] as const;

type SectionId = (typeof navItems)[number][0];

const recommendations: [string, string, string][] = [
  [
    "唤醒参考预算（启动 token）",
    "建议 3,000 ～ 6,000 tokens（默认参考线 6,000）",
    "控制开场简报的总篇幅：既够助手开局想起来，又不挤占太多聊天空间。只是提醒线，超出仍会完整发送，可按所用模型上下文大小微调。",
  ],
  [
    "全文常驻（核心记忆）",
    "1 ～ 3 篇（合计 ≤ 2,500 tokens）",
    "只放最核心的自我介绍、相处约定或长期原则。每篇都会整文带入每次新对话，放太多会很快占满启动预算。",
  ],
  [
    "概要常驻",
    "3 ～ 8 篇",
    "放经常用到、开场只需记住大概的主题或备忘（如长期偏好、当前主线项目）。只带标题和摘要，省空间又不容易忘。",
  ],
  [
    "近期范围 & 近期最多条数",
    "默认 30 天 · 最多 8 条",
    "控制开场带上最近几篇新记忆的摘要。聊天频繁可调成 7 ～ 14 天、8 ～ 12 条；不需要近期栏时，把条数设为 0 即可关闭。",
  ],
  [
    "动态主题最多展开数",
    "默认 8 个（建议 5 ～ 10 个）",
    "按最近活跃度自动展开这些主题的摘要与近况；其余主题仍会列出名字，助手看到就能按需去查。",
  ],
  [
    "重要程度",
    "默认 3 / 5",
    "普通记忆保持默认 3 分即可；特别常用、影响全局的调到 4 ～ 5 分；零散或临时记录调到 1 ～ 2 分。",
  ],
  [
    "单篇记忆长度",
    "尽量不超过 4,000 tokens",
    "太长不好定位重点也占空间。超过约 4,000 tokens 时「整理 → 异常」会提醒，拆成「主题 + 几篇详细记忆」更顺手。",
  ],
  [
    "语义搜索 · 向量",
    "新手先不开启",
    "本机自带的关键词搜索（BM25 / SQLite FTS5）配合主动回忆已能应付绝大多数日常场景，离线且免费。等记忆攒到几百篇、常遇到“只记得大意搜不到”时再配即可。",
  ],
  [
    "线索学习（实验功能）",
    "保持关闭",
    "尚未证实能稳定改善回答。如果想尝鲜，推荐门槛选「至少 2 个会话」，每次精读后建议选「最多 1 篇」。",
  ],
];

export function UserGuide() {
  const scroller = useRef<HTMLElement>(null);
  const [active, setActive] = useState<SectionId>(navItems[0][0]);

  useEffect(() => {
    const container = scroller.current;
    if (!container) return;
    function syncActive() {
      if (!container) return;
      if (
        container.scrollTop + container.clientHeight >=
        container.scrollHeight - 24
      ) {
        setActive(navItems[navItems.length - 1][0]);
        return;
      }
      const threshold = container.getBoundingClientRect().top + 110;
      let current: SectionId = navItems[0][0];
      for (const [id] of navItems) {
        const el = document.getElementById(id);
        if (el && el.getBoundingClientRect().top <= threshold) current = id;
      }
      setActive(current);
    }
    syncActive();
    container.addEventListener("scroll", syncActive, { passive: true });
    return () => container.removeEventListener("scroll", syncActive);
  }, []);

  function jumpTo(id: SectionId) {
    setActive(id);
    document.getElementById(id)?.scrollIntoView({
      behavior: "smooth",
      block: "start",
    });
  }

  return (
    <div className="guideShell">
      <aside className="guideNav" aria-label="使用说明目录">
        <div className="guideNavTitle">
          <span>本页目录</span>
        </div>
        <div className="guideNavList" role="navigation" aria-label="章节导航">
          {navItems.map(([id, label, Icon]) => (
            <button
              key={id}
              type="button"
              className="guideNavItem"
              aria-current={active === id ? "location" : undefined}
              onClick={() => jumpTo(id)}
            >
              <Icon aria-hidden="true" />
              <span>{label}</span>
            </button>
          ))}
        </div>
        <p className="guideNavFoot">
          平时照常和助手聊天即可，关掉控制面板网页后，助手依然正常使用记忆。
        </p>
      </aside>

      <main className="userGuide" ref={scroller}>
        <div className="guideContent">
          <div className="guideHero">
            <h1>使用说明</h1>
            <p className="guideLead">
              EchoMemo 让你的 AI
              助手在每次新聊天里依然记得你们说过的事。平时照常聊天就行，这个控制面板用来随时翻看、修改、整理记忆和调整设置。
            </p>
          </div>

          <section className="guideSection" id="guide-start">
            <div className="guideSectionHead">
              <span className="guideSectionIcon">
                <Compass aria-hidden="true" />
              </span>
              <h2>快速上手</h2>
            </div>
            <p className="guideIntro">
              看一个日常小例子，就能明白 EchoMemo 是怎么在后台帮你的：
            </p>

            <div className="guideStory">
              <div className="guideStoryCard">
                <span className="guideStoryWhen">今天聊天</span>
                <strong>随口立个约定</strong>
                <div className="guidePrompt">
                  <span className="guidePromptLabel">你说</span>
                  <span>“以后写周报，先给 3 条结论再列细节。”</span>
                </div>
                <p>助手会顺手把这条偏好记成一篇记忆，存进你电脑里的文件夹。</p>
              </div>
              <div className="guideStoryCard">
                <span className="guideStoryWhen">过几天 · 新开窗口</span>
                <strong>助手自然想起来</strong>
                <div className="guidePrompt">
                  <span className="guidePromptLabel">你说</span>
                  <span>“帮我整理这周的工作周报。”</span>
                </div>
                <p>
                  即使换了全新聊天，助手开场读到或一查就记起你的习惯，直接按你的方式写好。
                </p>
              </div>
              <div className="guideStoryCard">
                <span className="guideStoryWhen">随时打开这里</span>
                <strong>自己翻看与把关</strong>
                <p>
                  想知道助手到底记了什么、发现记偏了想改掉、或者想把重要约定设为每次开场必带，打开控制面板一眼就能看清、随时能改。
                </p>
              </div>
            </div>

            <div className="entryGrid three">
              <div className="entryCard">
                <div className="entryHead">
                  <BookOpen aria-hidden="true" />
                  日常看和改
                </div>
                <p>
                  去「阅读」翻看、新建或修改记忆，去「图谱」从全局看它们怎么相连。
                </p>
              </div>
              <div className="entryCard">
                <div className="entryHead">
                  <FolderKanban aria-hidden="true" />
                  定期做整理
                </div>
                <p>
                  记忆攒多了，在聊天里让助手帮忙整理，再到「整理」里审查或撤回。
                </p>
              </div>
              <div className="entryCard">
                <div className="entryHead">
                  <Radar aria-hidden="true" />
                  调开场和搜索
                </div>
                <p>
                  想看助手开场读到什么、或排查怎么搜不到某条记忆，去「召回」。
                </p>
              </div>
            </div>
          </section>

          <section className="guideSection" id="guide-memory">
            <div className="guideSectionHead">
              <span className="guideSectionIcon">
                <Layers aria-hidden="true" />
              </span>
              <h2>记忆概念与设置</h2>
            </div>
            <p className="guideIntro">
              所有记忆都是你电脑里的普通 Markdown
              文本文件。先看懂它们怎么组织在一起，面板里的每一栏就能一眼对上号。
            </p>

            <div className="guideDiagram" aria-label="记忆层级与关系示例">
              <p className="guideDiagramCaption">
                举个例子：分组、主题、详细记忆和关系边是怎么串起来的
              </p>
              <div className="diagramGroup">
                <div className="diagramRow">
                  <span className="diagramBadge">分组</span>
                  <strong>生活</strong>
                  <span className="diagramTopicHint">给主题分类的大标签</span>
                </div>
                <div className="diagramTopic">
                  <div className="diagramRow">
                    <span className="diagramBadge accent">主题</span>
                    <span className="diagramTopicTitle">新房装修</span>
                    <span className="diagramTopicHint">
                      汇总整体进度与当前决定
                    </span>
                  </div>
                  <div className="diagramCards">
                    <div className="diagramMemory">
                      <span className="diagramBadge">详细记忆</span>
                      <strong>5 月改选无主灯与浅色柜门</strong>
                      <small>最新改动，连一条边指向旧方案</small>
                    </div>
                    <div className="diagramEdge">
                      <span className="diagramEdgeLine">
                        更新了{" "}
                        <span className="diagramArrow" aria-hidden="true">
                          →
                        </span>
                      </span>
                      <span>关系（边）</span>
                    </div>
                    <div className="diagramMemory">
                      <span className="diagramBadge">详细记忆</span>
                      <strong>3 月初定橱柜与主灯方案</strong>
                      <small>保留原记录，方便查当初为什么这么选</small>
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <h3 className="guideSubhead">核心概念</h3>
            <dl className="guideCards">
              <div className="guideCard">
                <dt>详细记忆（单篇记忆卡片）</dt>
                <dd>
                  一张独立的笔记卡片，记录一件具体的事、一段经历、一条偏好或一次决定。日常聊完新增的内容大多是详细记忆。
                </dd>
              </div>
              <div className="guideCard">
                <dt>主题</dt>
                <dd>
                  把同一件事、同一个人或同一个项目的详细记忆聚在一起的“专题汇总页”，正文写整体情况和最新进展。同一篇详细记忆可以同时属于多个主题。
                </dd>
              </div>
              <div className="guideCard">
                <dt>分组 与 文件夹</dt>
                <dd>
                  <strong>分组</strong>
                  是给主题贴的大类标签（如“工作”“生活”），方便在目录里分类；
                  <strong>文件夹</strong>
                  是硬盘里实际存放文件的目录（如主题、笔记、日记），两者互不冲突。
                </dd>
              </div>
              <div className="guideCard">
                <dt>摘要 与 关键词</dt>
                <dd>
                  <strong>摘要</strong>
                  用一两句话写清这篇讲什么、什么时候用得上；
                  <strong>关键词</strong>
                  放平时会搜到的名称、简称或别名。写好这两项，助手才能一眼找对。
                </dd>
              </div>
              <div className="guideCard full">
                <dt>关系（边）与 文中双链</dt>
                <dd>
                  除了挂到主题下，两篇记忆还可以连上有方向的
                  <strong>关系（边）</strong>
                  ，告诉助手事情的新旧变化和来龙去脉；正文里也能用{" "}
                  <code>[[...]]</code> 双链直接引用另一篇记忆。关系边共有 5 种：
                  <ul className="guideRelRows">
                    <li>
                      <span className="relExample">
                        新通知 <span className="relArrow">更新了 →</span> 旧通知
                      </span>
                      <span>新内容改写了旧结论或旧安排</span>
                    </li>
                    <li>
                      <span className="relExample">
                        补充记录 <span className="relArrow">补充了 →</span>{" "}
                        原记录
                      </span>
                      <span>补充细节，两篇同时有效</span>
                    </li>
                    <li>
                      <span className="relExample">
                        总结经验 <span className="relArrow">依据是 →</span>{" "}
                        具体经历
                      </span>
                      <span>说明这条判断是从哪些材料得出来的</span>
                    </li>
                    <li>
                      <span className="relExample">
                        发生的事 <span className="relArrow">起因是 →</span>{" "}
                        触发原因
                      </span>
                      <span>有明确依据说明事情为什么发生</span>
                    </li>
                    <li>
                      <span className="relExample">
                        新主题 <span className="relArrow">承接自 →</span> 旧主题
                      </span>
                      <span>旧主题停用或合并后由新主题接手（仅主题）</span>
                    </li>
                  </ul>
                </dd>
              </div>
            </dl>

            <h3 className="guideSubhead">每篇记忆的三个常用设置</h3>
            <div className="guideAttrGroup">
              <div className="guideAttrBox">
                <div className="guideAttrTitle">
                  <strong>唤醒时常驻</strong>
                  <span>决定哪些内容随唤醒简报交给助手</span>
                </div>
                <div className="tierGrid">
                  <div className="tierCard">
                    <b>
                      <i className="pinMark none" aria-hidden="true" />
                      按需（默认）
                    </b>
                    <p>
                      平时静静存在库里，聊到相关话题时由助手自己查。绝大多数记忆保持这一档。
                    </p>
                  </div>
                  <div className="tierCard">
                    <b>
                      <i className="pinMark pinned" aria-hidden="true" />
                      概要
                    </b>
                    <p>
                      唤醒时带入标题和摘要。适合经常用到、只需记住大概的长期主题或备忘。
                    </p>
                  </div>
                  <div className="tierCard">
                    <b>
                      <i className="pinMark core" aria-hidden="true" />
                      全文
                    </b>
                    <p>
                      唤醒时带入整篇正文。只留给最核心的自我介绍、相处约定或原则。
                    </p>
                  </div>
                </div>
              </div>

              <div className="guideAttrBox">
                <div className="guideAttrTitle">
                  <strong>生命周期</strong>
                  <span>对应列表里每天看到的四色状态圆点</span>
                </div>
                <div className="statusGrid">
                  <div className="statusCard">
                    <b>
                      <i className="statusDot active" aria-hidden="true" />
                      活跃
                    </b>
                    <p>现在依然生效，或正在推进中。</p>
                  </div>
                  <div className="statusCard">
                    <b>
                      <i className="statusDot paused" aria-hidden="true" />
                      暂停
                    </b>
                    <p>暂时搁置，以后还会继续。</p>
                  </div>
                  <div className="statusCard">
                    <b>
                      <i className="statusDot completed" aria-hidden="true" />
                      已完成
                    </b>
                    <p>有明确终点，且已经办结。</p>
                  </div>
                  <div className="statusCard">
                    <b>
                      <i className="statusDot archived" aria-hidden="true" />
                      已归档
                    </b>
                    <p>只留作历史备查，退出日常动态展示。</p>
                  </div>
                </div>
                <p className="guideNote">
                  <strong>容易混淆的两点：</strong>「活跃」看的是
                  <strong>现在还生不生效</strong>
                  ，不是最近聊没聊过——个人喜好、相处约定、长期在用的电脑配置，哪怕很久没提也应保持「活跃」。另外，如果一篇记忆同时设为「常驻」和「已归档」，开场仍会带上它（但会标明已归档）。
                </p>
              </div>

              <div className="guideAttrBox">
                <div className="guideAttrTitle">
                  <strong>重要程度（1 ～ 5 分）</strong>
                  <span>分数越高，越容易在开场优先展开、搜索也更靠前</span>
                </div>
                <div className="scaleRow">
                  <div className="scaleItem">
                    <b>1 ～ 2 分</b>
                    <span>零散或临时记录，需要时能搜到就行</span>
                  </div>
                  <div className="scaleItem">
                    <b>3 分（默认）</b>
                    <span>普通日常记忆，大部分保持默认不用改</span>
                  </div>
                  <div className="scaleItem">
                    <b>4 ～ 5 分</b>
                    <span>特别常用、影响全局的重要约定或核心项目</span>
                  </div>
                </div>
              </div>
            </div>

            <h3 className="guideSubhead">在哪里查看和修改</h3>
            <div className="entryGrid">
              <div className="entryCard">
                <div className="entryHead">
                  <BookOpen aria-hidden="true" />
                  「阅读」
                </div>
                <p>
                  按主题、时间或文件夹翻看和搜索记忆。在编辑页单击关键词，点亮后每次唤醒都会展示。再点一次取消展示，仍可搜索。双击关键词可以改名。右侧可调整常驻、生命周期、重要程度与主题归属。顺着正文下方的「记忆脉络」能看到前后经过。
                </p>
              </div>
              <div className="entryCard">
                <div className="entryHead">
                  <Network aria-hidden="true" />
                  「图谱」
                </div>
                <p>
                  直观查看主题和详细记忆是怎么连成网的，也可以勾选叠加显示「更新了」「补充了」等关系边，点击任意圆点就能直接打开原文。
                </p>
              </div>
            </div>
          </section>

          <section className="guideSection" id="guide-recall">
            <div className="guideSectionHead">
              <span className="guideSectionIcon">
                <Radar aria-hidden="true" />
              </span>
              <h2>唤醒与召回</h2>
            </div>
            <p className="guideIntro">
              助手开场按规则读取简报，叫作<strong>唤醒</strong>
              。聊到具体事时再翻库查证，叫作<strong>召回</strong>。
            </p>

            <div className="stageGrid">
              <div className="stageCard">
                <strong>唤醒 · 开新聊天先读简报</strong>
                <div className="miniWakeBar" aria-hidden="true">
                  <i style={{ flex: 28, background: "var(--accent)" }} />
                  <i style={{ flex: 38, background: "var(--wake-topics)" }} />
                  <i style={{ flex: 24, background: "var(--wake-recent)" }} />
                  <i style={{ flex: 10, background: "var(--wake-glossary)" }} />
                </div>
                <div className="miniLegend">
                  <span>
                    <i style={{ background: "var(--accent)" }} />
                    全文常驻
                  </span>
                  <span>
                    <i style={{ background: "var(--wake-topics)" }} />
                    主题与概要常驻
                  </span>
                  <span>
                    <i style={{ background: "var(--wake-recent)" }} />
                    近期记忆
                  </span>
                  <span>
                    <i style={{ background: "var(--wake-glossary)" }} />
                    唤醒关键词
                  </span>
                </div>
                <p>
                  聊天软件加载规则后，助手应在首次回复前调用
                  memory_boot。近期记忆按事件日选取，补改旧日记不会让它变成今天发生的事。看到“已有更新”时，再读后续原文。
                </p>
              </div>

              <div className="stageCard">
                <strong>召回 · 聊到具体事按需查找</strong>
                <div className="flowPills" aria-hidden="true">
                  <span className="flowPill">翻目录</span>
                  <span className="flowSep">→</span>
                  <span className="flowPill">搜词 / 向量</span>
                  <span className="flowSep">→</span>
                  <span className="flowPill">顺关系</span>
                  <span className="flowSep">→</span>
                  <span className="flowPill">读原文</span>
                </div>
                <p>
                  开场简报没写细的内容，助手会在聊天过程中主动去库里检索、对照关系边并打开原文核实，不用你手动翻出来贴给它。
                </p>
              </div>
            </div>

            <h3 className="guideSubhead">四种召回能力</h3>
            <dl className="guideCards">
              <div className="guideCard">
                <dt>
                  主动回忆 · Agentic RAG{" "}
                  <span className="guideTag" data-tone="active">
                    始终可用
                  </span>
                </dt>
                <dd>
                  助手会结合当前对话自己决定怎么查：先看目录、换词搜、精读原文，或顺着「更新了」「依据是」等关系边继续核实。
                </dd>
              </div>
              <div className="guideCard">
                <dt>
                  关键词搜索（BM25 / SQLite FTS5）{" "}
                  <span className="guideTag" data-tone="active">
                    始终可用 · 纯本机
                  </span>
                </dt>
                <dd>
                  按字词匹配标题、关键词、摘要和正文。关键词可填别名或常用说法。「唤醒时展示」不额外增加检索分数。检索在本机完成，可同时查本库和别人共享给你的记忆。
                </dd>
              </div>
              <div className="guideCard">
                <dt>
                  语义搜索 · 向量{" "}
                  <span className="guideTag">可选 · 需外接接口</span>
                </dt>
                <dd>
                  只记得大意时，按意思相近帮你找。仅查本库。需自备兼容 OpenAI
                  Embeddings
                  的接口。授权后，后台会发送本库文字并持续补送变动，即使没有搜索也会更新。搜索还会发送查询和语境提示。启用前请核对接收方和费用。
                </dd>
              </div>
              <div className="guideCard">
                <dt>
                  线索学习{" "}
                  <span className="guideTag" data-tone="muted">
                    实验功能 · 默认关闭
                  </span>
                </dt>
                <dd>
                  在本机记录助手“读完 A 常接着读
                  B”的阅读习惯，以后精读时给一个参考提示。目前尚未证实能稳定改善回答，日常保持关闭即可。
                </dd>
              </div>
            </dl>

            <h3 className="guideSubhead">「召回」里的三个页面</h3>
            <div className="entryGrid three">
              <div className="entryCard">
                <div className="entryHead">
                  <Sunrise aria-hidden="true" />
                  唤醒设置
                </div>
                <p>
                  调整开场白、近期范围和动态主题数量，下方可直接预览开场正文与估算
                  token。保存后已连接的助手需重连才生效。
                </p>
              </div>
              <div className="entryCard">
                <div className="entryHead">
                  <Settings aria-hidden="true" />
                  召回设置
                </div>
                <p>
                  查看各项查找方式的状态，按需配置「语义搜索 ·
                  向量」接口，或开关「线索学习」。
                </p>
              </div>
              <div className="entryCard">
                <div className="entryHead">
                  <Radar aria-hidden="true" />
                  召回测试
                </div>
                <p>
                  输入一句话试查，看看不同方式会找到哪些记忆、为什么这样排，适合排查“助手怎么没想起某件事”（不计入使用统计）。
                </p>
              </div>
            </div>
          </section>

          <section className="guideSection" id="guide-organize">
            <div className="guideSectionHead">
              <span className="guideSectionIcon">
                <FolderKanban aria-hidden="true" />
              </span>
              <h2>整理、审查与恢复</h2>
            </div>
            <p className="guideIntro">
              记忆攒久了难免变散，你可以随时让助手帮忙回顾整理；所有改动都有账可查、不满意随时可撤回，误删也能找回。
            </p>

            <h3 className="guideSubhead">核心概念</h3>
            <dl className="guideCards">
              <div className="guideCard">
                <dt>自主整理（Dreaming）</dt>
                <dd>
                  让助手核对近期新增和变动的记忆，理顺关系、更新主题近况。顶部「待整理」统计尚未复核的篇目。接着上轮整理时，也可以让助手先看看上轮改了什么。
                  <div className="guidePrompt">
                    <span className="guidePromptLabel">试着对助手说</span>
                    <span>“帮我整理一下最近的新记忆”</span>
                  </div>
                </dd>
              </div>
              <div className="guideCard">
                <dt>归档和回收站有什么区别</dt>
                <dd>
                  <strong>已归档</strong>
                  用于保留以后可能查证的历史记录。归档后仍可搜索，已设为常驻的记忆也会继续出现在唤醒简报中。
                  <br />
                  <strong>回收站</strong>
                  移入后，搜索和唤醒都不再包含这篇记忆。找回时要保留原来的编号和位置。如果原主题也在回收站，先恢复主题。
                </dd>
              </div>
            </dl>

            <h3 className="guideSubhead">「整理」里的五个页面</h3>
            <div className="entryGrid">
              <div className="entryCard">
                <div className="entryHead">
                  <ListTree aria-hidden="true" />
                  浏览
                </div>
                <p>
                  按重要程度、生命周期、常驻状态筛选和排序全部记忆，适合批量调主题归属、分组、合并主题或归档。
                </p>
              </div>
              <div className="entryCard">
                <div className="entryHead">
                  <GitCompare aria-hidden="true" />
                  变更审查
                </div>
                <p>
                  逐行对比助手和自己的改动。撤回前可预览单个事项或整轮。某篇后来又改过时会保留现文，同一主题下其他独立的修改仍可撤回。
                </p>
              </div>
              <div className="entryCard">
                <div className="entryHead">
                  <ScanSearch aria-hidden="true" />
                  异常
                </div>
                <p>
                  自动给记忆库做体检，找出缺摘要或关键词、单篇过长（超 4,000
                  tokens）、关系指向自身、双链找不到目标或有同名歧义、未归类等需要留意的篇目。
                </p>
              </div>
              <div className="entryCard">
                <div className="entryHead">
                  <Trash2 aria-hidden="true" />
                  回收站
                </div>
                <p>查看原件和移入原因，核对恢复位置及共享影响后再找回。</p>
              </div>
              <div className="entryCard">
                <div className="entryHead">
                  <BookOpen aria-hidden="true" />
                  整理指南
                </div>
                <p>
                  查看或自定义助手整理记忆时遵守的说明。日常用内置默认即可（会随版本更新），有特殊习惯时再改。
                </p>
              </div>
            </div>
          </section>

          <section className="guideSection" id="guide-roles">
            <div className="guideSectionHead">
              <span className="guideSectionIcon">
                <Users aria-hidden="true" />
              </span>
              <h2>角色、共享与备份</h2>
            </div>
            <p className="guideIntro">
              每个角色有自己的记忆库。你可以指定哪些内容让其他角色查阅。搬家前先停止写入，退出后台。
            </p>

            <h3 className="guideSubhead">核心概念</h3>
            <dl className="guideCards">
              <div className="guideCard">
                <dt>角色（独立记忆库）</dt>
                <dd>
                  首次部署时，工作台会接入数据目录里已有的库和随包示例。以后可以在设置中选择「新建角色」或「接入已有库」。顶栏切换只影响当前窗口，聊天始终使用该软件的
                  MCP 设置指定的角色。
                </dd>
              </div>
              <div className="guideCard">
                <dt>共享（只读授权）</dt>
                <dd>
                  同一数据目录下的正式角色可以只读分享整库、主题或单篇记忆。「所有人」也包括以后新增的正式角色。撤销后，对方之前读过的内容仍可能留在聊天记录里。
                </dd>
              </div>
            </dl>

            <h3 className="guideSubhead">对应页面与日常维护</h3>
            <div className="entryGrid">
              <div className="entryCard">
                <div className="entryHead">
                  <UserRound aria-hidden="true" />
                  设置 → 角色与记忆库
                </div>
                <p>
                  新建时核对角色时区和今天的日期，可选填称呼和外部笔记库。也可以接入已有库，修改显示名或打开记忆目录。
                </p>
              </div>
              <div className="entryCard">
                <div className="entryHead">
                  <Share2 aria-hidden="true" />
                  设置 → 共享管理
                </div>
                <p>
                  查看和管理发出的共享与收到的只读授权，每次新增或撤销前都会先预览实际影响范围。
                </p>
              </div>
              <div className="entryCard">
                <div className="entryHead">
                  <ScrollText aria-hidden="true" />
                  设置 → 后台日志
                </div>
                <p>
                  遇到后台故障时可刷新查看近期记录，也可以点击「导出日志」下载文件，发给维护者排查。
                </p>
              </div>
              <div className="entryCard">
                <div className="entryHead">
                  <Plug aria-hidden="true" />
                  顶栏「助手连接」
                </div>
                <p>
                  查看当前接入的聊天软件和角色。同一个连接可以供多个聊天使用。助手找不到记忆时，先双击
                  EchoMemo 图标确认后台在运行，再让聊天软件重连。
                </p>
              </div>
              <div className="entryCard">
                <div className="entryHead">
                  <Download aria-hidden="true" />
                  设置 → 软件更新
                </div>
                <p>
                  Windows 发行包的默认后台启动时向 GitHub
                  检查一次正式版。看到红点可先读说明。保存各窗口的草稿，点「下载并重启」后再重连聊天软件。源码版不显示此项。
                </p>
              </div>
              <div className="entryCard">
                <div className="entryHead">
                  <HardDrive aria-hidden="true" />
                  备份与换电脑
                </div>
                <p>
                  复制整个 <code>Memory</code>{" "}
                  文件夹可带走原文、主题和关系。要保留设置、回收站和修改记录，需备份整个角色目录。外部笔记另行备份，换电脑后重新核对共享和向量设置。
                </p>
                <div className="guidePrompt">
                  <span className="guidePromptLabel">对助手说</span>
                  <span>“帮我完整备份 EchoMemo，再恢复到新电脑”</span>
                </div>
              </div>
            </div>
          </section>

          <section className="guideSection" id="guide-recommended">
            <div className="guideSectionHead">
              <span className="guideSectionIcon">
                <SlidersHorizontal aria-hidden="true" />
              </span>
              <h2>推荐配置</h2>
            </div>
            <p className="guideIntro">
              新手不用逐项研究参数，先沿用系统默认值和下面这组参考范围就能用得很顺，等记忆攒多了再慢慢微调。
            </p>

            <div className="quickStats">
              <div className="quickStat">
                <small>启动预算参考</small>
                <strong>3,000 ～ 6,000 tokens</strong>
                <span>面板默认参考线 6,000，仅作提醒不截断</span>
              </div>
              <div className="quickStat">
                <small>全文常驻</small>
                <strong>1 ～ 3 篇</strong>
                <span>只放核心自我与约定，合计尽量 ≤ 2,500 tokens</span>
              </div>
              <div className="quickStat">
                <small>开箱默认就很好用</small>
                <strong>30 天 · 8 条 / 8 主题</strong>
                <span>关键词搜索纯本机免费，向量和线索学习先不开</span>
              </div>
            </div>

            <div className="guideTableWrap">
              <table className="guideTable">
                <thead>
                  <tr>
                    <th>配置项</th>
                    <th>推荐值 / 默认值</th>
                    <th>怎么理解与什么时候调</th>
                  </tr>
                </thead>
                <tbody>
                  {recommendations.map(([item, value, note]) => (
                    <tr key={item}>
                      <td>{item}</td>
                      <td>{value}</td>
                      <td>{note}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      </main>
    </div>
  );
}
