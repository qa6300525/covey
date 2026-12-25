import React, { lazy, Suspense, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { AtSign, Code2, ExternalLink, FileText, Maximize2, MessagesSquare, Minimize2, Paperclip, Pencil, Plus, RotateCw, Square, X } from 'lucide-react';
import { toast } from 'sonner';
import type { SayFile, SayPayload, SlashCommandItem } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, usePeerSettings, useSendOutbox, useSettingsForTopic } from '@client/src/hooks/use-workbench';
import { peerUrlForTopic } from '@client/src/api/peer';
import { addPending, getDraft, patchPending, setDraft, type PendingFile } from '@client/src/lib/conv-store';
import { errorText } from '@client/src/lib/workbench-format';
import { blobOf, localImage, useAttachments, type Attachment } from './attachments';
import {
  applyTextPaste,
  fmtSize,
  htmlLinksToMarkdown,
  isTouchOnly,
  listEnter,
  listIndent,
  NEWLINE_KEY,
  SEND_KEY,
  shouldStartLite,
  slashAt,
  type SlashTrigger,
  type TextEdit,
} from './composerText';
import type { LaunchBox } from './launch';
import { LaunchLine, LaunchNote, LaunchPanel } from './LaunchPanel';
import { pref, setPref } from './lib';
import { ComposerSendButton, LiteComposer, type LiteUpgradeEvent } from './LiteComposer';
import type { EditHandle, Trigger } from './RichText';
import { mentionAt } from './room';
import { mentionToken, plainMentions } from './mention';
import type { MentionAttrs } from './mention';
import { STOPPING_WORD } from './opWords';
import { ThemeLayer } from './ThemeLayer';
import './composer.css';

const ImageAnnotator = lazy(() => import('./ImageAnnotator'));
// T379：按需异步加载 TipTap 富文本编辑器（463KB vendor-tiptap 不再同步打进对话路由首屏）
let richChunkPromise: Promise<{ default: typeof import('./RichText').RichText }> | null = null;
function loadRichText() {
  if (!richChunkPromise) richChunkPromise = import('./RichText').then((m) => ({ default: m.RichText }));
  return richChunkPromise;
}
const RichText = lazy(loadRichText);

/** 对话题说一句（发件箱 say）：先进“刚发出”的气泡，结果跟着发件行走。输入框和「继续」这类按钮共用。v20：可带附件（已传完的） */
export function useSay(topicKey: string): (text: string, baseSeq: number, files?: SayFile[], opts?: { queue?: boolean }) => void {
  const send = useSendOutbox();
  return (text: string, baseSeq: number, files: SayFile[] = [], opts?: { queue?: boolean }): void => {
    const value: string = text.trim();
    if (!value && !files.length) return;
    const id: string = newOpId();
    const shown: PendingFile[] = files.map((f: SayFile) => ({ name: f.name, mime: f.mime, ...(f.mime.startsWith('image/') ? localImage(f.id) ?? {} : {}) }));
    const payload: SayPayload = { text: value, ...(files.length ? { files } : {}), ...(opts?.queue ? { queue: true } : {}) };
    addPending(topicKey, {
      id, text: value, at: Date.now(), baseSeq, phase: 'sending', ...(shown.length ? { files: shown } : {}),
      retry: { kind: 'say', topic_key: topicKey, payload: { ...payload } }, draft: value,
    });
    send.mutate(
      { op_id: id, kind: 'say', topic_key: topicKey, payload: { ...payload } },
      { onSuccess: () => patchPending(topicKey, id, { phase: 'sent' }), onError: (e: Error) => patchPending(topicKey, id, { phase: 'failed', error: errorText(e) }) },
    );
  };
}

/** 源码模式：光标前正在打的 @ */
const mentionTrigger = (text: string, caret: number): Trigger | null => {
  const m = mentionAt(text, caret);
  return m ? { query: m.query, from: m.start, to: caret } : null;
};

const FALLBACK_SLASH_COMMANDS: SlashCommandItem[] = [
  { id: 'agy:cmd:goal', kind: 'command', harness: 'agy', name: 'goal', label: '/goal', description: '长任务目标模式：持续深入执行直到目标完全达成', insert: '/goal ' },
  { id: 'agy:cmd:plan', kind: 'command', harness: 'agy', name: 'plan', label: '/plan', description: '复杂任务先做分步规划，确认后再执行', insert: '/plan ' },
  { id: 'agy:cmd:boost', kind: 'command', harness: 'agy', name: 'boost', label: '/boost', description: '深度思考、战略规划、多视角分析与严格验证', insert: '/boost ' },
  { id: 'agy:cmd:teamwork', kind: 'command', harness: 'agy', name: 'teamwork', label: '/teamwork', description: '组建多 Agent 团队协作完成大型项目', insert: '/teamwork ' },
  { id: 'agy:cmd:grill-me', kind: 'command', harness: 'agy', name: 'grill-me', label: '/grill-me', description: '通过交互式提问对齐方案与设计细节', insert: '/grill-me ' },
  { id: 'agy:cmd:compact', kind: 'command', harness: 'agy', name: 'compact', label: '/compact', description: '压缩并总结当前对话上下文，释放上下文窗口', insert: '/compact ' },
  { id: 'agy:cmd:schedule', kind: 'command', harness: 'agy', name: 'schedule', label: '/schedule', description: '设置一次性定时器或周期性定时任务', insert: '/schedule ' },
  { id: 'agy:cmd:browser', kind: 'command', harness: 'agy', name: 'browser', label: '/browser', description: '打开内置浏览器访问网页或交互操作 Web 应用', insert: '/browser ' },
  { id: 'agy:cmd:learn', kind: 'command', harness: 'agy', name: 'learn', label: '/learn', description: '总结本次经验与偏好，沉淀为长期规则', insert: '/learn ' },
];

function matchSlashItems(items: SlashCommandItem[], trig: SlashTrigger | null, harness: string): SlashCommandItem[] {
  if (!trig) return [];
  const q: string = trig.query.trim().toLowerCase();
  const h: string = harness.toLowerCase();
  const filtered: SlashCommandItem[] = items.filter((it: SlashCommandItem) => {
    if (trig.prefix === '$' && it.kind !== 'skill') return false;
    if (!q) return !h || it.harness === h || it.kind === 'command';
    return (
      it.name.toLowerCase().includes(q)
      || it.label.toLowerCase().includes(q)
      || it.description.toLowerCase().includes(q)
    );
  });
  return filtered
    .sort((a: SlashCommandItem, b: SlashCommandItem) => {
      const aOwn: number = h && a.harness === h ? 0 : 1;
      const bOwn: number = h && b.harness === h ? 0 : 1;
      if (aOwn !== bOwn) return aOwn - bOwn;
      const aKind: number = a.kind === 'command' ? 0 : 1;
      const bKind: number = b.kind === 'command' ? 0 : 1;
      if (!q && aKind !== bKind) return aKind - bKind;
      const aPre: number = q && a.name.toLowerCase().startsWith(q) ? 0 : 1;
      const bPre: number = q && b.name.toLowerCase().startsWith(q) ? 0 : 1;
      if (aPre !== bPre) return aPre - bPre;
      return a.name.localeCompare(b.name);
    })
    .slice(0, 12);
}

/** 一次按键里大厅要看的部分（React 的和编辑器的按键事件都有） */
export interface KeyLike {
  key: string;
  metaKey: boolean;
  ctrlKey: boolean;
  preventDefault: () => void;
}

/** 外面能对输入框做的：聚焦、在末尾插几个字（和打字一样走 onValue，大厅和话题页的 @ 候选跟着变） */
export interface ComposerHandle {
  focus: () => void;
  insert: (s: string) => void;
  /** 插一枚 @ 胶囊：给了 range（正在打的“@查询词”）就换掉它，没给就插在光标处；源码模式写成 [@T586](covey-mention:…) 记号 */
  mention: (attrs: MentionAttrs, range?: Trigger) => void;
  /** 外部命令式写入草稿（如撤回排队消息/退回气泡/移除胶囊），避免父层 Conversation 托管 draft 导致每键重绘 */
  setText?: (v: string) => void;
  occupied?: boolean;
}

/** 大厅和话题页的输入框：上沿多一块（点到谁、由谁汇总、引用哪条、@ 候选）；按键先给 keys（@ 候选的上下键、回车、Esc），它返回 true 就不再往下走 */
export interface ComposerRoute {
  top: React.ReactNode;
  keys?: (e: KeyLike) => boolean;
  send: (text: string, files: SayFile[]) => boolean;
  /** 光标前正在打 @（查询词和位置）或不在打（null）：@ 候选跟着它；组字（中文输入法）时不会给 */
  onTrigger?: (t: Trigger | null) => void;
  /** 底栏左侧的小胶囊（由谁汇总）；手机放输入框上方一行 */
  chip?: React.ReactNode;
  /** 底栏 @ 快捷按钮（话题页点击在光标处插入 @ 以邀请模型子 Agent） */
  onAtClick?: () => void;
  /** 底栏「讨论室」独立按钮（话题页点击打开多模型讨论聊天室发起面板，不与 @ 子 Agent 混用） */
  onCouncilClick?: () => void;
  /** 当前话题是否已有正在进行的讨论聊天室 */
  councilActive?: boolean;
  /** 发送钮的 title：完整的去向（“由 T586 汇总，请 T505 协助”） */
  title?: string;
  /** 发起前就拦下的原因（协助方太多）：发送钮点不了，写着为什么 */
  blocked?: string;
}

/** 一个附件小卡：图片缩略图、文件图标 + 名字 + 大小；传的时候有进度，失败能重试，随时能删；本地原图支持原位标注 */
const Chip: React.FC<{
  a: Attachment;
  onRemove: () => void;
  onRetry: () => void;
  onOpen: () => void;
  onAnnotate?: () => void;
}> = ({ a, onRemove, onRetry, onOpen, onAnnotate }) => (
  <div className={`cp-att${a.phase === 'failed' ? ' bad' : ''}`} title={a.error ? `${a.name}：${a.error}` : a.name} data-testid="attachment">
    <button type="button" className="cp-open" onClick={onOpen} aria-label={`看 ${a.name}`} title={a.image ? '点开看大图' : blobOf(a.key) ? '在新标签页打开' : a.name}>
      {a.image && a.thumb ? <img src={a.thumb} alt="" className="cp-thumb" /> : <span className="cp-ficon"><FileText /></span>}
    </button>
    <span className="cp-meta" onClick={onOpen} role="presentation">
      <span className="cp-name">{a.name}</span>
      <span className="cp-size">
        {a.phase === 'uploading' ? `传 ${Math.round(a.progress * 100)}%` : a.phase === 'failed' ? '没传上' : fmtSize(a.size)}
      </span>
    </span>
    {onAnnotate ? (
      <button type="button" className="cp-x" onClick={onAnnotate} aria-label={`标注 ${a.name}`} title="标注图片（框选/箭头/马赛克/裁切）" data-testid="att-annotate">
        <Pencil />
      </button>
    ) : null}
    {a.phase === 'failed' ? (
      <button type="button" className="cp-x" onClick={onRetry} aria-label={`重传 ${a.name}`} title="重传">
        <RotateCw />
      </button>
    ) : null}
    <button type="button" className="cp-x" onClick={onRemove} aria-label={`删掉 ${a.name}`} title="删掉">
      <X />
    </button>
    {a.phase === 'uploading' ? <span className="cp-bar" style={{ width: `${Math.round(a.progress * 100)}%` }} /> : null}
  </div>
);

/** 草稿附件里的图点开看大图：有原文件就看原图，刷新过页面只剩小图；Esc、点空白处关，左右键换一张 */
const DraftLightbox: React.FC<{
  items: Attachment[];
  at: number;
  onAt: (i: number) => void;
  onAnnotate?: (key: string) => void;
  onClose: () => void;
}> = ({ items, at, onAt, onAnnotate, onClose }) => {
  const a: Attachment = items[at];
  const n: number = items.length;
  const [url, setUrl] = useState<string>('');
  useEffect(() => {
    const f: File | undefined = blobOf(a.key);
    if (!f) {
      setUrl(a.thumb ?? '');
      return undefined;
    }
    const u: string = URL.createObjectURL(f);
    setUrl(u);
    return () => URL.revokeObjectURL(u);
  }, [a.key, a.thumb]);
  useEffect(() => {
    const key = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        onClose();
      } else if (e.key === 'ArrowLeft' && n > 1) onAt((at - 1 + n) % n);
      else if (e.key === 'ArrowRight' && n > 1) onAt((at + 1) % n);
    };
    window.addEventListener('keydown', key, true);
    return () => window.removeEventListener('keydown', key, true);
  }, [at, n, onAt, onClose]);
  return createPortal(
    <ThemeLayer>
      <div className="lbx" role="dialog" aria-modal="true" aria-label="看大图" onClick={onClose}>
        <div className="lbx-top" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
          <span className="lbx-n">{n > 1 ? `${at + 1} / ${n}` : ''}</span>
          <span className="lbx-note">{a.name}{blobOf(a.key) ? '' : '（刷新过页面，只剩小图）'}</span>
          {onAnnotate && blobOf(a.key) ? (
            <button
              type="button"
              className="lbx-btn"
              onClick={() => {
                onClose();
                onAnnotate(a.key);
              }}
              title="标注这张图片"
              aria-label="标注图片"
            >
              <Pencil />
            </button>
          ) : null}
          {url && blobOf(a.key) ? (
            <a className="lbx-btn" href={url} target="_blank" rel="noreferrer" title="新标签页打开"><ExternalLink /></a>
          ) : null}
          <button type="button" className="lbx-btn" onClick={onClose} title="关闭（Esc）" aria-label="关闭"><X /></button>
        </div>
        <div className="lbx-stage">
          {url ? <img src={url} alt={a.name} onClick={(e: React.MouseEvent) => e.stopPropagation()} /> : <span className="lbx-gone">没有预览</span>}
        </div>
      </div>
    </ThemeLayer>,
    document.body,
  );
};

/**
 * 底部输入框（T616）：
 * - 桌面 Enter 发送、⌘/Ctrl+Enter 或 Shift+Enter 换行；手机 Enter 换行、发送钮发。列表项里按 Enter 续下一项，Tab / Shift+Tab 缩进列表项。
 * - 边写边渲染（RichText）：写 Markdown 直接变样子，发出去的仍是 Markdown 文字；「</>」切到源码（纯文字框），选择记在本机。
 * - 随内容长高（上限按对话区算），再高出滚动条；「放大」切成大编辑区，再点或 Esc 收回。
 * - 写的字和附件按对话存（换对话、刷新都在，发出去才清）；附件小卡点开看大图，文件在新标签页打开。
 * - 加号选文件（多选），也能粘贴图片、把文件拖进来；附件全部传完才能发。开新话题和答题时不带附件。
 * 有 value/onValue 时由外面管着写的字（有题在等时问题面板也要读它）。有 onSubmit 时发送交给它（有题在等时就是提交回答）：
 * 它返回 true 才清空输入框；canSubmit 管发送钮能不能点。config 是输入框下沿的配置栏（话题页的换配置），没有就显示 extra。
 */
export const Composer: React.FC<{
  topicKey: string;
  maxSeq: number;
  placeholder: string;
  hint?: React.ReactNode;
  onStop?: () => void;
  stopping?: boolean;
  extra?: React.ReactNode;
  config?: React.ReactNode;
  value?: string;
  onValue?: (v: string) => void;
  onSubmit?: (text: string) => boolean;
  canSubmit?: boolean;
  sendLabel?: string;
  inputRef?: React.Ref<ComposerHandle>;
  /** 大厅给：输入框上沿多一行“交给管家 / 开新话题”，切到开新话题时发出走 launch */
  launch?: LaunchBox | null;
  /** 新话题页：发出去总是开新话题；上沿的“交给管家 / 开新话题”和配置面板不画（页面自己画） */
  launchOnly?: boolean;
  /** 大厅给（T624）：输入框上沿的 @、引用条和 @ 候选；发出交给 route.send（它决定交给谁），返回 true 才清空 */
  route?: ComposerRoute | null;
  /** 话题执行中时：在「排队等待（默认）」与「插入本轮」之间切换；queueOnly（只有子 Agent 在做，没有本轮可插）时只排队、不出切换 */
  liveMode?: { mode: 'queue' | 'steer'; setMode: (m: 'queue' | 'steer') => void; queueOnly?: boolean };
  /** 输入框上方的待发消息队列栏（Codex 风格） */
  queuedSlot?: React.ReactNode;
  /** 排队模式下发送：不写入对话流气泡，直接进入待发队列栏 */
  onQueueEnqueue?: (text: string, files: SayFile[]) => void;
  /** 消息成功发出时的回调（用于立即把对话流拉回最底并恢复跟随） */
  onSent?: () => void;
  /** 当前话题所用 Harness（用于优先排序 /命令 和 skill 候选） */
  harness?: string;
  /** 停止键的说明（只有子 Agent 在做时写“停止 N 个子 Agent”）；不给就是停止这一轮 */
  stopTitle?: string;
  /** 空框按 ↑ 撤回最近一条未投递排队消息 */
  onUpArrowRecall?: () => boolean;
  /** 双击 Esc 倒计时提示文字（高亮显示在底栏/输入栏上方） */
  escHint?: string;
}> = ({ topicKey, maxSeq, placeholder: basePlaceholder, hint, onStop, stopping = false, extra, config, value, onValue, onSubmit, canSubmit, sendLabel: baseLabel = '发送', inputRef, launch, route, launchOnly = false, liveMode, queuedSlot, onQueueEnqueue, onSent, harness, stopTitle, onUpArrowRecall, escHint }) => {
  const [own, setOwn] = useState<string>(() => getDraft(topicKey));
  const text: string = value ?? own;
  const desktop: boolean = useIsDesktop();
  const box: LaunchBox | null = launch && !onSubmit ? launch : null;
  const fresh: boolean = !!box && (launchOnly || box.mode === 'new');
  const uploadPeerUrl: string | undefined = fresh ? box?.peerUrl : peerUrlForTopic(topicKey);
  const attConv: string = fresh && box?.peerUrl ? `${topicKey}::${box.peerUrl}` : topicKey;
  const say = useSay(topicKey);
  const att = useAttachments(attConv, uploadPeerUrl);
  const topicSettingsQ = useSettingsForTopic(topicKey);
  const peerSettingsQ = usePeerSettings(false, box?.peerUrl);
  const settingsQ = fresh && box?.peerUrl ? peerSettingsQ : topicSettingsQ;
  const [slashTrig, setSlashTrig] = useState<SlashTrigger | null>(null);
  const [slashIdx, setSlashIdx] = useState<number>(0);
  const [big, setBig] = useState<boolean>(false);
  /** 看 Markdown 源码（纯文字框）；默认边写边渲染。记在本机 */
  const [source, setSourceState] = useState<boolean>(() => pref('composer_source', '0') === '1');
  const setSource = (v: boolean): void => {
    setPref('composer_source', v ? '1' : '0');
    setSourceState(v);
  };
  /** 首屏轻量模式（UI-B2′）：未聚焦且无草稿/附件时先挂 LiteComposer，触发交互即同帧升格 */
  const [upgraded, setUpgraded] = useState<boolean>(() => !shouldStartLite({
    desktop,
    source: pref('composer_source', '0') === '1',
    hasDraft: Boolean((value ?? getDraft(topicKey)).length),
    hasAttachments: att.items.length > 0,
  }));
  const isLite: boolean = !upgraded && shouldStartLite({
    desktop,
    source,
    hasDraft: text.length > 0,
    hasAttachments: att.items.length > 0,
  });
  const pendingUpgradeRef = useRef<{
    focus?: boolean;
    caret?: { start: number; end: number };
    insertText?: string;
    mentionArgs?: { attrs: MentionAttrs; range?: Trigger };
    afterAction?: 'at' | 'council';
  } | null>(null);
  const [drag, setDrag] = useState<boolean>(false);
  const [viewing, setViewing] = useState<number | null>(null);
  const [annotatingKey, setAnnotatingKey] = useState<string | null>(null);
  /** 手机：加号点开的小菜单（图片或文件、@ 模型） */
  const [plusOpen, setPlusOpen] = useState<boolean>(false);
  const plusRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!plusOpen) return undefined;
    const onDown = (e: PointerEvent): void => {
      if (plusRef.current && !plusRef.current.contains(e.target as Node)) setPlusOpen(false);
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setPlusOpen(false);
    };
    document.addEventListener('pointerdown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('pointerdown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [plusOpen]);
  const localRef = useRef<HTMLTextAreaElement | null>(null);
  const rich = useRef<EditHandle | null>(null);
  /** 对话区（.conv）变高变矮时重算输入框的上限 */
  const [room, setRoom] = useState<number>(0);
  const pick = useRef<HTMLInputElement | null>(null);
  /** 改写后要放回的光标（列表续行、缩进） */
  const caret = useRef<{ start: number; end: number } | null>(null);
  const focus = (): void => {
    if (isLite) {
      pendingUpgradeRef.current = { ...(pendingUpgradeRef.current ?? {}), focus: true };
      setUpgraded(true);
      return;
    }
    if (source) localRef.current?.focus();
    else rich.current?.focus();
  };
  // 插字：边写边渲染时交给编辑器（走它的 onUpdate），源码框直接改值、光标放到最后
  const insert = (s: string): void => {
    if (isLite) {
      pendingUpgradeRef.current = { ...(pendingUpgradeRef.current ?? {}), focus: true, insertText: s };
      setUpgraded(true);
      return;
    }
    if (!source) {
      rich.current?.insert(s);
      return;
    }
    const v: string = text + s;
    change(v);
    route?.onTrigger?.(mentionTrigger(v, v.length));
    caret.current = { start: v.length, end: v.length };
    localRef.current?.focus();
  };
  // 源码模式：把“@查询词”（或光标处）换成胶囊记号
  const mention = (attrs: MentionAttrs, range?: Trigger): void => {
    if (isLite) {
      pendingUpgradeRef.current = { ...(pendingUpgradeRef.current ?? {}), focus: true, mentionArgs: { attrs, range } };
      setUpgraded(true);
      return;
    }
    if (!source) {
      rich.current?.mention(attrs, range);
      return;
    }
    const at: number = localRef.current?.selectionStart ?? text.length;
    const from: number = range?.from ?? at;
    const to: number = range?.to ?? at;
    const put: string = `${mentionToken(attrs.key, attrs.label)} `;
    const v: string = text.slice(0, from) + put + text.slice(to);
    change(v);
    route?.onTrigger?.(null);
    caret.current = { start: from + put.length, end: from + put.length };
    localRef.current?.focus();
  };
  const isControlled: boolean = value !== undefined;
  const setTextImperative = (v: string): void => {
    if (!isControlled) setOwn(v);
    setDraft(topicKey, v);
    onValue?.(v);
  };
  useImperativeHandle(inputRef, () => ({ focus, insert, mention, setText: setTextImperative, occupied: !!text || att.items.length > 0 }));
  const change = (v: string): void => {
    if (!isControlled) setOwn(v);
    setDraft(topicKey, v);
    onValue?.(v);
  };
  const handleLiteUpgrade = (ev: LiteUpgradeEvent): void => {
    if (ev.text !== undefined && ev.text !== text) {
      change(ev.text);
    }
    if (ev.openSource) setSource(true);
    if (ev.openBig) setBig(true);
    pendingUpgradeRef.current = {
      focus: ev.focus ?? true,
      caret: ev.caret,
      afterAction: ev.afterAction,
    };
    setUpgraded(true);
  };
  const flushPendingUpgrade = useCallback((handle: EditHandle | null): void => {
    const pending = pendingUpgradeRef.current;
    if (!pending) return;
    if (!source && !handle) return;
    pendingUpgradeRef.current = null;
    if (pending.insertText) {
      if (source) {
        const v: string = text + pending.insertText;
        change(v);
        route?.onTrigger?.(mentionTrigger(v, v.length));
        caret.current = { start: v.length, end: v.length };
        localRef.current?.focus();
      } else {
        handle?.insert(pending.insertText);
      }
      return;
    }
    if (pending.mentionArgs) {
      if (!source && handle) handle.mention(pending.mentionArgs.attrs, pending.mentionArgs.range);
      else mention(pending.mentionArgs.attrs, pending.mentionArgs.range);
      return;
    }
    if (pending.afterAction === 'at') {
      route?.onAtClick?.();
      return;
    }
    if (pending.focus) {
      if (source) {
        localRef.current?.focus();
        if (pending.caret && localRef.current) {
          localRef.current.setSelectionRange(pending.caret.start, pending.caret.end);
        }
      } else {
        handle?.focus();
        if (text) {
          const pos: number = pending.caret?.end ?? text.length;
          const st: SlashTrigger | null = slashAt(text, pos);
          if (st) {
            setSlashTrig(st);
            setSlashIdx(0);
          }
          const mt: Trigger | null = mentionTrigger(text, pos);
          if (mt) route?.onTrigger?.(mt);
        }
      }
    }
  }, [source, text, route]);
  const bindRichRef = useCallback((handle: EditHandle | null): void => {
    rich.current = handle;
    if (handle && pendingUpgradeRef.current) {
      flushPendingUpgrade(handle);
    }
  }, [flushPendingUpgrade]);
  useLayoutEffect(() => {
    if (isLite || !pendingUpgradeRef.current) return;
    if (source || rich.current) {
      flushPendingUpgrade(rich.current);
    }
  }, [isLite, source, flushPendingUpgrade]);
  const activeHarness: string = fresh
    ? (box?.data.models.find((m) => m.key === box.sel.model)?.harness ?? '')
    : (harness ?? '');
  const slashCatalog: SlashCommandItem[] = settingsQ.data?.data?.launch?.commands?.length
    ? settingsQ.data.data.launch.commands
    : FALLBACK_SLASH_COMMANDS;
  const slashMatches: SlashCommandItem[] = matchSlashItems(slashCatalog, slashTrig, activeHarness);
  const applySlash = (item: SlashCommandItem): void => {
    const trig: SlashTrigger | null = slashTrig;
    setSlashTrig(null);
    setSlashIdx(0);
    if (!trig) return;
    if (!source) {
      rich.current?.replaceRange(trig.from, trig.to, item.insert);
      return;
    }
    const v: string = text.slice(0, trig.from) + item.insert + text.slice(trig.to);
    change(v);
    const pos: number = trig.from + item.insert.length;
    caret.current = { start: pos, end: pos };
    localRef.current?.focus();
  };
  const slashKeys = (e: KeyLike): boolean => {
    if (!slashTrig) return false;
    if (e.key === 'Escape') {
      e.preventDefault();
      setSlashTrig(null);
      return true;
    }
    if (!slashMatches.length) return false;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      setSlashIdx((i: number) => (i + (e.key === 'ArrowDown' ? 1 : slashMatches.length - 1)) % slashMatches.length);
      return true;
    }
    if ((e.key === 'Enter' && !e.metaKey && !e.ctrlKey) || e.key === 'Tab') {
      e.preventDefault();
      applySlash(slashMatches[Math.min(slashIdx, slashMatches.length - 1)]);
      return true;
    }
    return false;
  };
  const mergedKeys = (e: KeyLike): boolean => {
    if (slashKeys(e) || route?.keys?.(e)) return true;
    const ke = e as Partial<KeyboardEvent>;
    if (
      e.key === 'ArrowUp'
      && !e.metaKey
      && !e.ctrlKey
      && !ke.altKey
      && !ke.shiftKey
      && !big
      && !text.trim()
      && att.items.length === 0
      && onUpArrowRecall?.()
    ) {
      e.preventDefault();
      return true;
    }
    return false;
  };
  const placeholder: string = fresh ? '写下要开的新话题：要做什么' : basePlaceholder;
  const sendLabel: string = fresh ? '开始任务' : liveMode && !onSubmit ? (liveMode.mode === 'queue' ? '加入队列' : '插入本轮') : baseLabel;
  // 开新话题、答题时不带附件
  const noFiles: string = onSubmit ? '答题时不带附件，答完再发' : '';

  // 随内容长高：先放开高度量 scrollHeight，再夹到上限；放大时取能放下的最大高度。
  // 上限按对话区（.conv）实际的高算，不按窗口：飞书里嵌着的页面窗口比看得见的区域高，按窗口算会把底下的按钮栏顶出去（T616 17:30）。
  const syncHeight = useCallback((): void => {
    const el: HTMLElement | null = source ? localRef.current : (rich.current?.box() ?? null);
    if (!el) return;
    const shell: HTMLElement | null = el.closest('.composer, .mcomp');
    const conv: HTMLElement | null = el.closest('.conv');
    const vh: number = window.innerHeight || 800;
    const space: number = conv?.clientHeight || vh;
    // 输入框里除了编辑区以外的部分（附件卡、按钮栏、提示行）
    const chrome: number = (shell ? shell.offsetHeight - el.offsetHeight : 60) + 34;
    // 不在对话区里（新话题页）：从编辑区顶上到窗口底，留出下面的按钮栏和提示行
    const below: number = shell ? shell.getBoundingClientRect().bottom - el.getBoundingClientRect().bottom + 34 : 60;
    const limit: number = conv ? space - chrome - (big ? 24 : 96) : Math.max(96, vh - el.getBoundingClientRect().top - below - 16);
    const fit = (want: number): number => Math.max(26, Math.min(want, limit));
    if (big) {
      el.style.height = `${fit(Math.round(space * 0.85))}px`;
      el.style.overflowY = 'auto';
      return;
    }
    const max: number = fit(Math.round(vh * (desktop ? 0.4 : 0.3)));
    if (!text) {
      el.style.height = '';
      el.style.maxHeight = `${max}px`;
      el.style.overflowY = 'hidden';
      el.scrollTop = 0;
      return;
    }
    el.style.maxHeight = `${max}px`;
    el.style.height = 'auto';
    const want: number = el.scrollHeight + 2;
    el.style.height = `${Math.min(want, max)}px`;
    el.style.overflowY = want > max ? 'auto' : 'hidden';
    if (want <= max) el.scrollTop = 0;
  }, [big, desktop, source, text]);
  useLayoutEffect(() => {
    syncHeight();
  }, [syncHeight, text, room, att.items.length, isLite]);
  useEffect(() => {
    const conv: Element | null | undefined = (source ? localRef.current : rich.current?.box())?.closest('.conv');
    if (!conv || typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(() => setRoom(conv.clientHeight));
    ro.observe(conv);
    return () => ro.disconnect();
  }, [source]);
  useLayoutEffect(() => {
    const el: HTMLTextAreaElement | null = localRef.current;
    const c = caret.current;
    if (el && c) {
      el.setSelectionRange(c.start, c.end);
      caret.current = null;
    }
  }, [text]);
  // 换话题、发出去以后退出放大
  useEffect(() => setBig(false), [topicKey]);
  // 放大时 Esc 收回：焦点在放大钮、预览上也算
  useEffect(() => {
    if (!big) return undefined;
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape' && !e.isComposing) setBig(false);
    };
    document.addEventListener('keydown', esc);
    return () => document.removeEventListener('keydown', esc);
  }, [big]);
  const toggleBig = (): void => {
    setBig(!big);
    window.requestAnimationFrame(focus);
  };

  const apply = (r: TextEdit | null, e: React.KeyboardEvent): boolean => {
    if (!r) return false;
    e.preventDefault();
    caret.current = { start: r.start, end: r.end };
    change(r.value);
    return true;
  };
  const done = (): void => {
    change('');
    att.clear();
    setBig(false);
    setSlashTrig(null);
    window.requestAnimationFrame(() => syncHeight());
  };
  const submit = (): void => {
    if (box && fresh) {
      if (!att.ready) {
        toast.message(att.items.some((a: Attachment) => a.phase === 'failed') ? '有附件没传上，重传或删掉再发' : '附件还在传，传完再发');
        return;
      }
      // v25：附件随第一轮一起交给新话题
      box.send(plainMentions(text), () => {
        change('');
        att.clear();
        setBig(false);
      }, att.files);
      return;
    }
    if (onSubmit) {
      if (onSubmit(text)) {
        change('');
        setBig(false);
        onSent?.();
      }
      return;
    }
    if (!att.ready) {
      toast.message(att.items.some((a: Attachment) => a.phase === 'failed') ? '有附件没传上，重传或删掉再发' : '附件还在传，传完再发');
      return;
    }
    if (!text.trim() && !att.files.length) return;
    if (route) {
      if (route.blocked) {
        toast.message(route.blocked);
        return;
      }
      if (route.send(text, att.files)) {
        done();
        onSent?.();
      }
      return;
    }
    if (liveMode && !onSubmit && liveMode.mode === 'queue' && onQueueEnqueue) {
      onQueueEnqueue(text, att.files);
      done();
      onSent?.();
      return;
    }
    say(text, maxSeq, att.files, liveMode && !onSubmit && liveMode.mode === 'queue' ? { queue: true } : undefined);
    done();
    onSent?.();
  };
  const sendable: boolean = onSubmit
    ? !!canSubmit
    : fresh
      ? !!text.trim() && box?.phase !== 'sending' && !box?.executionBlocked && att.ready
      : (!!text.trim() || att.items.length > 0) && att.ready && !route?.blocked;
  const addFiles = (list: FileList | File[] | null | undefined): void => {
    if (!list || !Array.from(list).length) return;
    if (noFiles) {
      toast.message(noFiles);
      return;
    }
    const note: string = att.add(list);
    if (note) toast.message(note);
  };
  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>): void => {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (mergedKeys(e)) return;
    const el: HTMLTextAreaElement = e.currentTarget;
    if (e.key === 'Tab' && !e.altKey && !e.metaKey && !e.ctrlKey) {
      apply(listIndent(el.value, el.selectionStart, el.selectionEnd, e.shiftKey), e);
      return;
    }
    if (e.key !== 'Enter') return;
    if (e.metaKey || e.ctrlKey) {
      e.preventDefault();
      const s: number = el.selectionStart;
      const end: number = el.selectionEnd;
      const edit: TextEdit | null = listEnter(el.value, s, end);
      if (edit) {
        caret.current = { start: edit.start, end: edit.end };
        change(edit.value);
      } else {
        const next: string = `${el.value.slice(0, s)}\n${el.value.slice(end)}`;
        caret.current = { start: s + 1, end: s + 1 };
        change(next);
      }
      return;
    }
    if (e.shiftKey || e.altKey || isTouchOnly()) return;
    e.preventDefault();
    submit();
  };
  const onPaste = (e: React.ClipboardEvent<HTMLTextAreaElement>): void => {
    const files: File[] = Array.from(e.clipboardData?.files ?? []);
    if (files.length) {
      e.preventDefault();
      addFiles(files);
      return;
    }
    const html: string = e.clipboardData?.getData('text/html') ?? '';
    const plain: string = e.clipboardData?.getData('text/plain') ?? '';
    const md: string | null = htmlLinksToMarkdown(html, plain);
    if (md === null) return;
    e.preventDefault();
    const el: HTMLTextAreaElement = e.currentTarget;
    const edit: TextEdit = applyTextPaste(el.value, el.selectionStart ?? el.value.length, el.selectionEnd ?? el.value.length, md);
    caret.current = { start: edit.start, end: edit.end };
    change(edit.value);
  };
  const onRichPasteCapture = (e: React.ClipboardEvent<HTMLDivElement>): void => {
    if (source) return;
    const files: File[] = Array.from(e.clipboardData?.files ?? []);
    if (files.length) return;
    const html: string = e.clipboardData?.getData('text/html') ?? '';
    const plain: string = e.clipboardData?.getData('text/plain') ?? '';
    const md: string | null = htmlLinksToMarkdown(html, plain);
    if (md === null) return;
    e.preventDefault();
    e.stopPropagation();
    const inserted: boolean = typeof document.execCommand === 'function' && document.execCommand('insertText', false, md);
    if (!inserted) rich.current?.insert(md);
  };
  const dropProps = {
    onDragOver: (e: React.DragEvent): void => {
      if (!Array.from(e.dataTransfer?.types ?? []).includes('Files')) return;
      e.preventDefault();
      setDrag(true);
    },
    onDragLeave: (e: React.DragEvent): void => {
      if (e.currentTarget.contains(e.relatedTarget as Node | null)) return;
      setDrag(false);
    },
    onDrop: (e: React.DragEvent): void => {
      if (!e.dataTransfer?.files?.length) return;
      e.preventDefault();
      setDrag(false);
      addFiles(e.dataTransfer.files);
    },
  };
  const area = !source ? (
    <div className="cp-richwrap" onPasteCapture={onRichPasteCapture}>
      <Suspense
        fallback={(
          <textarea
            value={text}
            rows={1}
            placeholder={placeholder}
            aria-label={placeholder}
            className={big ? 'big' : undefined}
            autoFocus={Boolean(pendingUpgradeRef.current?.focus)}
            onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => change(e.target.value)}
            onKeyDown={onKeyDown}
          />
        )}
      >
        <RichText
          ref={bindRichRef}
          value={text}
          onChange={change}
          placeholder={placeholder}
          onSubmit={submit}
          onKey={mergedKeys}
          onTrigger={route?.onTrigger}
          onSlashTrigger={(t: SlashTrigger | null) => {
            setSlashTrig(t);
            if (t) setSlashIdx(0);
          }}
          onLayout={syncHeight}
          onFiles={addFiles}
          className={big ? 'big' : undefined}
        />
      </Suspense>
    </div>
  ) : (
    <textarea
      ref={localRef}
      value={text}
      rows={1}
      placeholder={placeholder}
      aria-label={placeholder}
      className={big ? 'big' : undefined}
      onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => {
        change(e.target.value);
        const composing: boolean = !!(e.nativeEvent as InputEvent).isComposing;
        const pos: number = e.target.selectionStart ?? e.target.value.length;
        // 组字（中文输入法）时不弹候选
        route?.onTrigger?.(composing ? null : mentionTrigger(e.target.value, pos));
        const st: SlashTrigger | null = composing ? null : slashAt(e.target.value, pos);
        setSlashTrig(st);
        if (st) setSlashIdx(0);
      }}
      onSelect={(e: React.SyntheticEvent<HTMLTextAreaElement>) => {
        const pos: number = e.currentTarget.selectionStart ?? 0;
        route?.onTrigger?.(mentionTrigger(e.currentTarget.value, pos));
        setSlashTrig(slashAt(e.currentTarget.value, pos));
      }}
      onCompositionEnd={(e: React.CompositionEvent<HTMLTextAreaElement>) => {
        const pos: number = e.currentTarget.selectionStart ?? 0;
        route?.onTrigger?.(mentionTrigger(e.currentTarget.value, pos));
        setSlashTrig(slashAt(e.currentTarget.value, pos));
      }}
      onBlur={() => setSlashTrig(null)}
      onKeyDown={onKeyDown}
      onPaste={onPaste}
    />
  );
  const images: Attachment[] = att.items.filter((a: Attachment) => a.image && (a.thumb || blobOf(a.key)));
  const openChip = (a: Attachment): void => {
    const i: number = images.findIndex((x: Attachment) => x.key === a.key);
    if (i >= 0) {
      setViewing(i);
      return;
    }
    const f: File | undefined = blobOf(a.key);
    if (f) {
      const u: string = URL.createObjectURL(f);
      window.open(u, '_blank', 'noopener');
      window.setTimeout(() => URL.revokeObjectURL(u), 60000);
    } else toast.message('刷新过页面，这个文件只留了名字；发出后 Covey 那边照样拿得到');
  };
  const annotatingAtt: Attachment | undefined = annotatingKey
    ? att.items.find((a: Attachment) => a.key === annotatingKey)
    : undefined;
  const annotatingFile: File | undefined = annotatingAtt ? blobOf(annotatingAtt.key) : undefined;
  const chips = att.items.length ? (
    <div className="cp-atts">
      {att.items.map((a: Attachment) => (
        <Chip
          key={a.key}
          a={a}
          onRemove={() => att.remove(a.key)}
          onRetry={() => att.retry(a.key)}
          onOpen={() => openChip(a)}
          onAnnotate={a.image && blobOf(a.key) ? () => setAnnotatingKey(a.key) : undefined}
        />
      ))}
      {viewing !== null && images[viewing] ? (
        <DraftLightbox
          items={images}
          at={viewing}
          onAt={setViewing}
          onAnnotate={(key: string) => setAnnotatingKey(key)}
          onClose={() => setViewing(null)}
        />
      ) : null}
      {annotatingAtt && annotatingFile ? (
        <Suspense fallback={null}>
          <ImageAnnotator
            file={annotatingFile}
            name={annotatingAtt.name}
            onClose={() => setAnnotatingKey(null)}
            onSave={(nextFile: File) => {
              const err: string = att.replace(annotatingAtt.key, nextFile);
              if (err) {
                toast.error(err);
                return;
              }
              setAnnotatingKey(null);
              toast.message('已应用图片标注');
            }}
          />
        </Suspense>
      ) : null}
    </div>
  ) : null;
  const fileInput = (
    <input
      ref={pick}
      type="file"
      multiple
      hidden
      onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
        addFiles(e.target.files);
        e.target.value = '';
      }}
    />
  );
  const plus = (
    <button
      type="button"
      className="cp-ic"
      onClick={() => pick.current?.click()}
      disabled={!!noFiles}
      aria-label="添加图片或文件"
      title={noFiles || '添加图片或文件（也可以粘贴、拖进来）'}
    >
      <Plus />
    </button>
  );
  const atBtn = !fresh && route?.onAtClick ? (
    <button
      type="button"
      className="cp-ic"
      onClick={route.onAtClick}
      aria-label="邀请模型作为子 Agent"
      title="邀请其他模型作为完整子 Agent 来工作（也可直接输入 @）"
      data-testid="at-model-btn"
    >
      <AtSign />
    </button>
  ) : null;
  const councilBtn = !fresh && route?.onCouncilClick ? (
    <button
      type="button"
      className={`mc-invite${route.councilActive ? ' open' : ''}`}
      onClick={route.onCouncilClick}
      aria-label={route.councilActive ? '查看正在聊的讨论聊天室' : '开启多模型讨论聊天室'}
      title={route.councilActive ? '当前话题有正在聊的讨论聊天室，点击定位查看' : '独立开启多模型讨论聊天室（选主持人与 2–4 位嘉宾围绕议题交锋）'}
      data-testid="council-open-btn"
    >
      <MessagesSquare />
      {route.councilActive ? '讨论室在聊' : '讨论室'}
    </button>
  ) : null;
  const tools = (
    <>
      <button type="button" className={`cp-ic${source ? ' on' : ''}`} onClick={() => { setSource(!source); window.requestAnimationFrame(() => (source ? rich.current?.focus() : localRef.current?.focus())); }} aria-pressed={source} aria-label="Markdown 源码" title={source ? '回到边写边渲染' : '看 Markdown 源码'}>
        <Code2 />
      </button>
      <button type="button" className={`cp-ic${big ? ' on' : ''}`} onClick={toggleBig} aria-pressed={big} aria-label={big ? '收回' : '放大'} title={big ? '收回（Esc）' : '放大编辑'}>
        {big ? <Minimize2 /> : <Maximize2 />}
      </button>
    </>
  );
  const slashPopup = slashTrig && slashMatches.length ? (
    <div className="cp-slash" role="listbox" aria-label="命令与 Skill 候选">
      <div className="cp-slash-h">
        <span>命令与 Skills</span>
        <span className="t3">↑↓ 选择 · Enter 插入 · Esc 关闭</span>
      </div>
      <div className="cp-slash-list">
        {slashMatches.map((it: SlashCommandItem, idx: number) => (
          <button
            key={it.id}
            type="button"
            role="option"
            aria-selected={idx === Math.min(slashIdx, slashMatches.length - 1)}
            className={`cp-slash-item${idx === Math.min(slashIdx, slashMatches.length - 1) ? ' on' : ''}`}
            onMouseDown={(e: React.MouseEvent) => {
              e.preventDefault();
              applySlash(it);
            }}
          >
            <span className="cp-slash-lbl">{it.label}</span>
            <span className={`cp-slash-tag ${it.kind}`}>{it.harness} · {it.kind === 'command' ? '命令' : 'skill'}</span>
            <span className="cp-slash-desc">{it.description}</span>
          </button>
        ))}
      </div>
    </div>
  ) : null;
  const modeToggle = liveMode && !liveMode.queueOnly && !fresh && !onSubmit ? (
    <span className="cp-qmode" role="group" aria-label="发送方式">
      <button
        type="button"
        className={liveMode.mode === 'queue' ? 'on' : undefined}
        aria-pressed={liveMode.mode === 'queue'}
        onClick={() => liveMode.setMode('queue')}
        title="加入队列，等当前这轮结束后自动执行"
      >
        排队
      </button>
      <button
        type="button"
        className={liveMode.mode === 'steer' ? 'on' : undefined}
        aria-pressed={liveMode.mode === 'steer'}
        onClick={() => liveMode.setMode('steer')}
        title="立即作为补充插入当前正在执行的这一轮"
      >
        插入本轮
      </button>
    </span>
  ) : null;
  if (isLite) {
    return (
      <div onPointerEnter={() => { void loadRichText(); }}>
        <LiteComposer
          desktop={desktop}
          placeholder={placeholder}
          hint={hint}
          escHint={escHint}
          extra={extra}
          config={config}
          box={box}
          fresh={fresh}
          launchOnly={launchOnly}
          route={route}
          queuedSlot={queuedSlot}
          modeToggle={modeToggle}
          noFiles={noFiles}
          sendable={sendable}
          sendLabel={sendLabel}
          onStop={onStop}
          stopping={stopping}
          stopTitle={stopTitle}
          onSubmit={submit}
          onFiles={addFiles}
          onUpArrowRecall={onUpArrowRecall}
          onUpgrade={(ev: LiteUpgradeEvent) => {
            void loadRichText();
            handleLiteUpgrade(ev);
          }}
        />
      </div>
    );
  }
  if (!desktop) {
    const canExtra: boolean = !fresh && !!(route?.onAtClick || route?.onCouncilClick);
    // 没字没附件、也没有可提交的回答时，这个位置才是停止
    const showStop: boolean = (!!onStop || stopping) && !sendable && !text.trim() && att.items.length === 0;
    return (
      <>
        {box && !launchOnly ? <LaunchLine box={box} /> : null}
        {box && fresh && !launchOnly && box.open ? <LaunchPanel box={box} /> : null}
        {box && fresh && !launchOnly ? <LaunchNote box={box} /> : null}
        {config ? <div className="mcfg">{config}</div> : null}
        {queuedSlot}
        {escHint ? <div className="cp-esc-banner" role="status">{escHint}</div> : null}
        {slashPopup}
        {modeToggle ? <div className="mcqmode">{modeToggle}</div> : null}
        {route?.top ? <div className="mcroute">{route.top}</div> : null}
        {route?.chip && !fresh ? <div className="mcchip">{route.chip}</div> : null}
        {chips ? <div className="mcatts">{chips}</div> : null}
        <div className={`mcomp${drag ? ' drag' : ''}`} {...dropProps}>
          {fileInput}
          {/* 一行只留三样：加号、输入框、发送（或停止）。@ 与讨论室收在加号里；任务在跑、还没打字时发送键的位置是停止，打了字变回发送 */}
          <div className="pl-wrap" ref={plusRef}>
            <button
              type="button"
              className={`pl${plusOpen ? ' on' : ''}`}
              onClick={() => (canExtra ? setPlusOpen(!plusOpen) : pick.current?.click())}
              disabled={!canExtra && !!noFiles}
              aria-label={canExtra ? '添加附件、邀请子 Agent 或开启讨论室' : '添加图片或文件'}
              aria-expanded={canExtra ? plusOpen : undefined}
              title={canExtra ? '添加图片文件、邀请子 Agent 或开启讨论聊天室' : noFiles || '添加图片或文件'}
              style={{ border: 0 }}
            >
              <Plus />
            </button>
            {canExtra && plusOpen ? (
              <div className="pl-menu" role="menu">
                <button
                  type="button"
                  role="menuitem"
                  disabled={!!noFiles}
                  onClick={() => {
                    setPlusOpen(false);
                    pick.current?.click();
                  }}
                >
                  <Paperclip /> 图片或文件
                </button>
                {route?.onAtClick ? (
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="at-model-btn"
                    onClick={() => {
                      setPlusOpen(false);
                      route.onAtClick?.();
                    }}
                  >
                    <AtSign /> 邀请模型当子 Agent
                  </button>
                ) : null}
                {route?.onCouncilClick ? (
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="council-open-btn"
                    onClick={() => {
                      setPlusOpen(false);
                      route.onCouncilClick?.();
                    }}
                  >
                    <MessagesSquare /> {route.councilActive ? '查看正在聊的讨论室' : '讨论聊天室'}
                  </button>
                ) : null}
              </div>
            ) : null}
          </div>
          <div className="in" style={{ padding: '6px 14px', display: 'flex', alignItems: 'center' }}>
            {area}
          </div>
          <ComposerSendButton
            mobile
            showStop={showStop}
            stopping={stopping}
            onStop={onStop}
            stopTitle={stopTitle}
            sendable={sendable}
            sendLabel={sendLabel}
            sendTitle={route?.blocked || route?.title || sendLabel}
            onSubmit={submit}
          />
        </div>
      </>
    );
  }
  return (
    <>
      {box && fresh && !launchOnly && box.open ? <LaunchPanel box={box} /> : null}
      {queuedSlot}
      <div className={`composer${big ? ' big' : ''}${drag ? ' drag' : ''}`} {...dropProps}>
        {slashPopup}
        {fileInput}
        {box && !launchOnly ? <LaunchLine box={box} /> : null}
        {box && fresh && !launchOnly ? <LaunchNote box={box} /> : null}
        {route && !fresh ? route.top : null}
        {chips}
        {area}
        <div className="bar">
          {plus}
          {atBtn}
          {councilBtn}
          {route?.chip && !fresh ? <span className="cp-chip">{route.chip}</span> : null}
          {config ?? <span className="t3" style={{ fontSize: 12 }}>{extra}</span>}
          {config && extra ? <span className="t3 cp-extra" style={{ fontSize: 12 }}>{extra}</span> : null}
          <span className="sp" />
          {escHint ? (
            <span className="cp-kbhint cp-esc-warn" role="status">{escHint}</span>
          ) : (
            <span className="cp-kbhint" title={`${SEND_KEY} 发送 · ${NEWLINE_KEY} 换行`}>{hint ?? `${SEND_KEY} 发送`}</span>
          )}
          {modeToggle}
          {tools}
          {onStop || stopping ? (
            <button
              type="button"
              className={`stopb${stopping ? ' stopping' : ''}`}
              onClick={stopping ? undefined : onStop}
              disabled={stopping}
              aria-busy={stopping}
              aria-label={stopping ? '正在停' : undefined}
              title={stopTitle}
            >
              <Square /> {stopping ? STOPPING_WORD : '停止'}
            </button>
          ) : null}
          <ComposerSendButton
            mobile={false}
            sendable={sendable}
            sendLabel={sendLabel}
            sendTitle={route?.blocked || `${route?.title ? `${route.title}：` : ''}${sendLabel}（${SEND_KEY}）`}
            onSubmit={submit}
          />
        </div>
        {drag ? <div className="cp-drop">松开就加进附件</div> : null}
      </div>
    </>
  );
};
