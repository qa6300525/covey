/**
 * 通用聊天结构化卡片与摘要卡渲染组件（平台中立、零裸色、复用 Md.tsx 与暖石色板）：
 * - ImCardView：支持色带标题、标签、Markdown、rich 富文本（文字色调与行内彩色标签）、两列短字段、
 *   按 width（auto/权重/像素）与 align/valign 排版的分栏、行内 Markdown 折叠面板/表格/注释、
 *   缺图可读占位、轻量化 text 按钮与无真实可点交互时隐藏原应用底栏；
 * - ImSummaryCardView：链接、细分文档、名片与合并转发摘要卡（支持封面图与原地展开/详情弹窗）。
 */
import React, { useState } from 'react';
import {
  BookOpen,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  FileSpreadsheet,
  FileText,
  GitBranch,
  Image as ImageIcon,
  Link2,
  Presentation,
  Table2,
  UserRound,
  Users,
} from 'lucide-react';
import { Md } from './Md';
import { cleanImPreviewText } from './imTextClean';
import { IM_BLOB_PRIO, useImImageBlob } from './imMediaBlob';
import {
  buildCardColumnsTemplate,
  formatAttachmentSize,
  shouldShowCardSourceAppNote,
  type ImCard,
  type ImCardAction,
  type ImCardBlock,
  type ImCardField,
  type ImCardTable,
  type ImCardTag,
  type ImCardTone,
  type ImRichBlock,
  type ImRichSpan,
  type ImSummaryCard,
} from './imChat';

function toneClass(tone?: ImCardTone): string {
  return tone ? `tone-${tone}` : 'tone-default';
}

const CardTableBlock: React.FC<{
  table: ImCardTable;
  inLink?: boolean;
  disableTopicLinks?: boolean;
}> = ({ table, inLink = false, disableTopicLinks = false }) => {
  const limit: number = Math.max(1, table.pageSize ?? 10);
  const [expanded, setExpanded] = useState<boolean>(false);
  const shown: string[][] = expanded || table.rows.length <= limit ? table.rows : table.rows.slice(0, limit);
  const hasMore: boolean = table.rows.length > limit;
  return (
    <div className="im-card-table-box" data-testid="im-card-table">
      <div className="im-card-table-wrap">
        <table className="im-card-table">
          <thead>
            <tr>
              {table.columns.map((col: string, cIdx: number) => (
                <th key={cIdx}>
                  <div className="im-card-cell-md">
                    <Md body={col} breaks inLink={inLink} disableTopicLinks={disableTopicLinks} />
                  </div>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((row: string[], rIdx: number) => (
              <tr key={rIdx}>
                {table.columns.map((_, cIdx: number) => (
                  <td key={cIdx}>
                    <div className="im-card-cell-md">
                      <Md body={row[cIdx] ?? ''} breaks inLink={inLink} disableTopicLinks={disableTopicLinks} />
                    </div>
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {hasMore ? (
        <button
          type="button"
          className="im-card-table-more"
          onClick={(e) => {
            e.stopPropagation();
            setExpanded((v) => !v);
          }}
        >
          {expanded ? '收起表格' : `展开全部 ${table.rows.length} 行`}
        </button>
      ) : null}
    </div>
  );
};

/**
 * 识别卡片字段里常见的「首行标签 + 换行 + 字段值」写法（如 `**提交人**\n张三` 或 `审批事由：\n权限申请`），
 * 拆成次级灰字标签与主字内容两层；其余复杂 Markdown 维持原样渲染。
 */
function splitFieldLabelValue(raw: string): { label: string; value: string } | null {
  const normalized: string = raw.replace(/\r\n/gu, '\n').trim();
  const nl: number = normalized.indexOf('\n');
  if (nl === -1) return null;
  const firstLine: string = normalized.slice(0, nl).trim();
  const rest: string = normalized.slice(nl + 1).trim();
  if (!firstLine || !rest) return null;
  const boldMatch: RegExpMatchArray | null = firstLine.match(/^\*\*([^*\n]{1,28})\*\*[:：]?$/u);
  if (boldMatch) {
    const label: string = boldMatch[1].trim().replace(/[:：]$/u, '');
    return label ? { label, value: rest } : null;
  }
  if (/^(?:[#>`\-+]|\*\s|\d+\.\s)/u.test(firstLine) || firstLine.includes('](')) return null;
  const plainLabel: string = firstLine.replace(/[:：]$/u, '').trim();
  if (plainLabel.length >= 1 && plainLabel.length <= 20 && !/[`*_~[\]<>]/u.test(plainLabel)) {
    return { label: plainLabel, value: rest };
  }
  return null;
}

/** 连续 short 字段两列并排，非 short 字段独占整行 */
const CardFieldsBlock: React.FC<{
  items: readonly ImCardField[];
  inLink?: boolean;
  disableTopicLinks?: boolean;
}> = ({ items, inLink = false, disableTopicLinks = false }) => {
  const groups: Array<{ short: boolean; items: ImCardField[] }> = [];
  for (const item of items) {
    const isShort: boolean = Boolean(item.short);
    const last = groups[groups.length - 1];
    if (isShort && last && last.short) {
      last.items.push(item);
    } else {
      groups.push({ short: isShort, items: [item] });
    }
  }
  return (
    <div className="im-card-fields">
      {groups.map((g, gIdx) => (
        <div key={gIdx} className={g.short ? 'im-card-fields-grid' : 'im-card-fields-full'}>
          {g.items.map((fi, fIdx) => {
            const pair = splitFieldLabelValue(fi.markdown);
            return (
              <div key={fIdx} className="im-card-field">
                {pair ? (
                  <>
                    <div className="im-card-field-label">{pair.label}</div>
                    <div className="im-card-field-val im-card-md">
                      <Md body={pair.value} breaks inLink={inLink} disableTopicLinks={disableTopicLinks} />
                    </div>
                  </>
                ) : (
                  <div className="im-card-md">
                    <Md body={fi.markdown} breaks inLink={inLink} disableTopicLinks={disableTopicLinks} />
                  </div>
                )}
              </div>
            );
          })}
        </div>
      ))}
    </div>
  );
};

/** 独立回退渲染卡片内 rich 块（文字 tone 色调与行内彩色 tag 标签）；主消息流可注入完整渲染器以复用图片与官方小表情 */
function renderFallbackRichSpans(spans: readonly ImRichSpan[], inLink = false): React.ReactNode {
  return spans.map((sp: ImRichSpan, idx: number) => {
    if (sp.type === 'tag') {
      return (
        <span key={idx} className={`im-card-tag short is-inline ${toneClass(sp.tone)}${sp.solid ? ' is-solid' : ''}`} data-testid="im-rich-tag">
          {sp.text}
        </span>
      );
    }
    if (sp.type === 'at') {
      return (
        <span key={idx} className={`im-at-chip${sp.isAll || sp.isSelf ? ' is-me' : ' is-other'}`}>
          {sp.isAll ? '@所有人' : `@${sp.name}`}
        </span>
      );
    }
    if (sp.type === 'link') {
      const label: string = sp.docTitle || sp.text || sp.href || '';
      if (sp.href && !inLink) {
        return (
          <a
            key={idx}
            href={sp.href}
            target="_blank"
            rel="noopener noreferrer"
            className="im-msg-link"
            onClick={(e) => e.stopPropagation()}
          >
            {label}
          </a>
        );
      }
      return sp.href ? (
        <span key={idx} className="im-msg-link">
          {label}
        </span>
      ) : (
        <React.Fragment key={idx}>{label}</React.Fragment>
      );
    }
    if (sp.type === 'emotion') {
      const tip: string = sp.label || sp.key;
      return (
        <span key={idx} className={sp.emoji ? 'im-rich-emo' : 'im-rich-emo is-txt short'} title={tip}>
          {sp.emoji || `[${tip}]`}
        </span>
      );
    }
    let node: React.ReactNode = sp.text;
    const marks = sp.marks;
    if (marks && marks.length > 0) {
      if (marks.includes('code')) node = <code className="im-rich-code">{node}</code>;
      if (marks.includes('strikethrough')) node = <s>{node}</s>;
      if (marks.includes('underline')) node = <u>{node}</u>;
      if (marks.includes('italic')) node = <em>{node}</em>;
      if (marks.includes('bold')) node = <strong>{node}</strong>;
    }
    if (sp.tone && sp.tone !== 'default') {
      return (
        <span key={idx} className={`im-rich-tone ${toneClass(sp.tone)}`} data-testid="im-rich-tone">
          {node}
        </span>
      );
    }
    return <React.Fragment key={idx}>{node}</React.Fragment>;
  });
}

const FallbackRichBlocks: React.FC<{ blocks: readonly ImRichBlock[]; inLink?: boolean }> = ({
  blocks,
  inLink = false,
}) => (
  <div className="im-rich-blocks" data-testid="im-card-rich-blocks">
    {blocks.map((b: ImRichBlock, idx: number) => {
      if (b.type === 'paragraph') {
        return <p key={idx} className="im-rich-p">{renderFallbackRichSpans(b.spans, inLink)}</p>;
      }
      if (b.type === 'heading') {
        const lvl = Math.min(4, Math.max(1, b.level || 3));
        return <div key={idx} className={`im-rich-h is-h${lvl}`}>{renderFallbackRichSpans(b.spans, inLink)}</div>;
      }
      if (b.type === 'quote') {
        return <blockquote key={idx} className="im-rich-quote">{renderFallbackRichSpans(b.spans, inLink)}</blockquote>;
      }
      if (b.type === 'list_item') {
        return (
          <div key={idx} className="im-rich-li">
            <span className="im-rich-li-m" aria-hidden="true">{b.ordered ? `${b.index ?? 1}.` : '•'}</span>
            <span className="im-rich-li-b">{renderFallbackRichSpans(b.spans, inLink)}</span>
          </div>
        );
      }
      if (b.type === 'code_block') {
        return <pre key={idx} className="im-card-code-fb"><code>{b.code}</code></pre>;
      }
      if (b.type === 'divider') {
        return <hr key={idx} className="im-card-div" />;
      }
      if (b.type === 'image') {
        return (
          <div key={idx} className="im-card-media-stub" data-testid="im-card-image-placeholder">
            <ImageIcon aria-hidden="true" />
            <span>卡片图片</span>
          </div>
        );
      }
      return null;
    })}
  </div>
);

interface BlockRenderContext {
  renderImage?: (block: Extract<ImCardBlock, { type: 'image' }>) => React.ReactNode;
  renderFile?: (block: Extract<ImCardBlock, { type: 'file' }>) => React.ReactNode;
  renderRich?: (blocks: readonly ImRichBlock[]) => React.ReactNode;
  inLink?: boolean;
  inSolid?: boolean;
}

const CardBlocks: React.FC<{
  blocks: readonly ImCardBlock[];
  ctx: BlockRenderContext;
}> = ({ blocks, ctx }) => {
  const inLink: boolean = Boolean(ctx.inLink);
  const disableTopicLinks: boolean = Boolean(ctx.inLink || ctx.inSolid);
  return (
    <>
      {blocks.map((b, idx) => {
        switch (b.type) {
          case 'markdown':
            return (
              <div key={idx} className={`im-card-md${b.size ? ` is-size-${b.size}` : ''}`}>
                <Md body={b.content} breaks disableTopicLinks={disableTopicLinks} inLink={inLink} />
              </div>
            );
          case 'rich':
            return (
              <div key={idx} className={`im-card-rich${b.size ? ` is-size-${b.size}` : ''}`} data-testid="im-card-rich">
                {ctx.renderRich ? ctx.renderRich(b.blocks) : <FallbackRichBlocks blocks={b.blocks} inLink={inLink} />}
              </div>
            );
          case 'divider':
            return <hr key={idx} className={`im-card-div${b.spacing === 'tight' ? ' is-tight' : ''}`} />;
          case 'fields':
            return (
              <CardFieldsBlock
                key={idx}
                items={b.items}
                inLink={inLink}
                disableTopicLinks={disableTopicLinks}
              />
            );
        case 'columns': {
          const tpl: string = buildCardColumnsTemplate(b.columns);
          const isActGrid: boolean =
            b.columns.length >= 3
            && b.columns.every(
              (col) =>
                col.blocks.length > 0
                && col.blocks.every((cb) => cb.type === 'actions' && cb.items.every((a) => a.kind === 'button')),
            );
          const colsCls: string = [
            'im-card-cols',
            b.gap ? `is-gap-${b.gap}` : '',
            b.wrap === 'never' ? 'is-nowrap' : '',
            isActGrid ? 'is-act-grid' : '',
            b.tone && b.tone !== 'default' ? toneClass(b.tone) : '',
          ]
            .filter(Boolean)
            .join(' ');
          return (
            <div
              key={idx}
              className={colsCls}
              data-testid="im-card-cols"
              style={{ ['--im-card-cols' as string]: tpl } as React.CSSProperties}
            >
              {b.columns.map((col, cIdx) => {
                const cls = [
                  'im-card-col',
                  col.tone ? toneClass(col.tone) : '',
                  col.align ? `is-align-${col.align}` : '',
                  col.valign ? `is-valign-${col.valign}` : '',
                  col.padding ? `is-pad-${col.padding}` : '',
                ]
                  .filter(Boolean)
                  .join(' ');
                return (
                  <div key={cIdx} className={cls}>
                    <CardBlocks blocks={col.blocks} ctx={ctx} />
                  </div>
                );
              })}
            </div>
          );
        }
        case 'panel': {
          const iconPos = b.iconPosition ?? 'left';
          const panelCls: string = [
            'im-card-panel',
            b.borderless ? 'is-borderless' : '',
            `is-icon-${iconPos}`,
            b.titleSize ? `is-title-${b.titleSize}` : '',
            b.titleTone ? `is-title-tone-${b.titleTone}` : '',
          ]
            .filter(Boolean)
            .join(' ');
          return (
            <details
              key={idx}
              className={panelCls}
              open={Boolean(b.expanded)}
              onClick={(e) => e.stopPropagation()}
            >
              <summary className="im-card-panel-sum">
                {iconPos === 'left' ? <ChevronDown className="im-card-panel-chev" aria-hidden="true" /> : null}
                <span className="im-card-panel-title-md">
                  <Md body={b.title} disableTopicLinks={disableTopicLinks} inLink={inLink} />
                </span>
                {iconPos !== 'left' ? <ChevronDown className="im-card-panel-chev" aria-hidden="true" /> : null}
              </summary>
              <div className="im-card-panel-body">
                <CardBlocks blocks={b.blocks} ctx={ctx} />
              </div>
            </details>
          );
        }
        case 'table':
          return (
            <CardTableBlock
              key={idx}
              table={b.table}
              inLink={inLink}
              disableTopicLinks={disableTopicLinks}
            />
          );
        case 'image': {
          const customNode = ctx.renderImage ? ctx.renderImage(b) : null;
          const isExplicitSmall: boolean = Boolean(
            b.compact || b.width !== undefined || b.height !== undefined,
          );
          if (customNode) {
            return (
              <div
                key={idx}
                className={`im-card-media${isExplicitSmall ? ' is-sized' : ''}`}
                data-testid="im-card-media"
              >
                {customNode}
              </div>
            );
          }
          if (b.width !== undefined && b.height !== undefined && b.width <= 48 && b.height <= 48) {
            const stubRadius: string | undefined =
              b.radius === 'full' ? '50%' : b.radius !== undefined ? `${b.radius}px` : undefined;
            return (
              <div
                key={idx}
                className="im-card-media-stub is-mini"
                style={{
                  width: `${b.width}px`,
                  height: `${b.height}px`,
                  ...(stubRadius ? { borderRadius: stubRadius } : {}),
                }}
                data-testid="im-card-image-placeholder"
                title={b.alt || '卡片图片（缺少预览资源）'}
              >
                <ImageIcon aria-hidden="true" />
              </div>
            );
          }
          return (
            <div key={idx} className="im-card-media-stub" data-testid="im-card-image-placeholder">
              <ImageIcon aria-hidden="true" />
              <span>{b.alt || '卡片图片（缺少预览资源）'}</span>
            </div>
          );
        }
        case 'file':
          if (ctx.renderFile) {
            return (
              <div key={idx} className="im-card-media">
                {ctx.renderFile(b)}
              </div>
            );
          }
          return (
            <div key={idx} className="im-card-file-stub">
              <FileText aria-hidden="true" />
              <span className="im-card-file-name">{b.name}</span>
              {b.sizeBytes !== undefined ? (
                <span className="im-card-file-sz short">{formatAttachmentSize(b.sizeBytes)}</span>
              ) : null}
            </div>
          );
        case 'note':
          return (
            <div key={idx} className="im-card-note" data-testid="im-card-note">
              <div className="im-card-note-md">
                <Md body={b.content} breaks disableTopicLinks={disableTopicLinks} inLink={inLink} />
              </div>
            </div>
          );
        case 'tags':
          return (
            <div key={idx} className="im-card-tags">
              {b.items.map((tg: ImCardTag, tIdx) => (
                <span key={tIdx} className={`im-card-tag short ${toneClass(tg.tone)}${tg.solid ? ' is-solid' : ''}`}>
                  {tg.text}
                </span>
              ))}
            </div>
          );
        case 'actions':
          return (
            <div key={idx} className="im-card-acts" onClick={(e) => e.stopPropagation()}>
              {b.items.map((act: ImCardAction, aIdx) => {
                const styleCls: string = act.style ? `is-${act.style}` : 'is-default';
                const sizeCls: string = act.size ? ` is-size-${act.size}` : '';
                const fillCls: string = act.width === 'fill' ? ' is-fill' : '';
                if (act.kind === 'select' || act.kind === 'picker') {
                  const displayText: string = act.placeholder || act.label;
                  return (
                    <div
                      key={aIdx}
                      className={`im-card-act-ctrl is-select${sizeCls}${fillCls}${act.disabled === true ? ' is-disabled' : ''}`}
                      role="combobox"
                      aria-expanded={false}
                      aria-disabled="true"
                      data-testid="im-card-act-select"
                      title={act.disabled === true ? displayText : '该选项需在原应用中操作'}
                    >
                      <span className="im-card-act-ctrl-text">{displayText}</span>
                      <ChevronDown className="im-card-act-ctrl-chev" aria-hidden="true" />
                    </div>
                  );
                }
                if (act.kind === 'input') {
                  const displayText: string = act.placeholder || act.label;
                  return (
                    <div
                      key={aIdx}
                      className={`im-card-act-ctrl is-input${act.multiline ? ' is-multiline' : ''}${sizeCls}${fillCls}${act.disabled === true ? ' is-disabled' : ''}`}
                      role="textbox"
                      aria-readonly="true"
                      aria-disabled="true"
                      data-testid="im-card-act-input"
                      title={act.disabled === true ? displayText : '该输入需在原应用中操作'}
                    >
                      <span className="im-card-act-ctrl-text">{displayText}</span>
                    </div>
                  );
                }
                if (act.url && act.disabled !== true && !inLink) {
                  return (
                    <a
                      key={aIdx}
                      href={act.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={`im-card-act-btn is-link ${styleCls}${sizeCls}${fillCls}`}
                      data-testid="im-card-act-link"
                    >
                      <span>{act.label}</span>
                      <ExternalLink aria-hidden="true" />
                    </a>
                  );
                }
                const stateCls: string = act.disabled === true ? 'is-disabled' : 'is-readonly';
                return (
                  <button
                    key={aIdx}
                    type="button"
                    className={`im-card-act-btn ${stateCls} ${styleCls}${sizeCls}${fillCls}`}
                    disabled
                    title={act.disabled === true ? act.label : '该交互需在原应用中操作'}
                  >
                    <span>{act.label}</span>
                  </button>
                );
              })}
            </div>
          );
        case 'container': {
          // 外层已画成 <a> 时，内层带 url 的容器退为 <div>，避免嵌套 <a>；同时向下透传实心底上下文
          const renderAsLink: boolean = Boolean(b.url && !inLink);
          const nextInSolid: boolean = Boolean(ctx.inSolid || b.solid);
          const nextCtx: BlockRenderContext =
            renderAsLink || nextInSolid !== Boolean(ctx.inSolid)
              ? { ...ctx, inLink: Boolean(inLink || renderAsLink), inSolid: nextInSolid }
              : ctx;
          const boxCls: string = [
            'im-card-box',
            toneClass(b.tone),
            b.border === false ? 'is-borderless' : '',
            b.solid ? 'is-solid' : '',
            b.padding ? `is-pad-${b.padding}` : '',
            b.width ? `is-width-${b.width}` : '',
            b.height !== undefined ? 'has-height' : '',
            renderAsLink ? 'is-link' : '',
          ]
            .filter(Boolean)
            .join(' ');
          const boxStyle: React.CSSProperties | undefined =
            b.radius !== undefined || b.height !== undefined
              ? {
                  ...(b.radius !== undefined ? { borderRadius: `${b.radius}px` } : {}),
                  ...(b.height !== undefined ? { minHeight: `${b.height}px` } : {}),
                }
              : undefined;
          if (renderAsLink && b.url) {
            return (
              <a
                key={idx}
                href={b.url}
                target="_blank"
                rel="noopener noreferrer"
                className={boxCls}
                style={boxStyle}
                data-testid="im-card-box-link"
                onClick={(e) => e.stopPropagation()}
              >
                <CardBlocks blocks={b.blocks} ctx={nextCtx} />
              </a>
            );
          }
          return (
            <div key={idx} className={boxCls} style={boxStyle}>
              <CardBlocks blocks={b.blocks} ctx={nextCtx} />
            </div>
          );
        }
        case 'unsupported':
          return (
            <div key={idx} className="im-card-unsup">
              {b.label}
            </div>
          );
        default:
          return null;
      }
    })}
    </>
  );
};

export const ImCardView: React.FC<{
  card: ImCard;
  openUrl?: string | null;
  openExternalLabel?: string;
  renderImage?: (block: Extract<ImCardBlock, { type: 'image' }>) => React.ReactNode;
  renderFile?: (block: Extract<ImCardBlock, { type: 'file' }>) => React.ReactNode;
  renderRich?: (blocks: readonly ImRichBlock[]) => React.ReactNode;
}> = ({ card, openUrl, openExternalLabel, renderImage, renderFile, renderRich }) => {
  const hdr = card.header;
  // 卡头外链图标只认显式 headerUrl，避免把整卡兜底链接 hdr.openUrl 画成卡头多余外链图标
  const headerLinkUrl: string | null = card.headerUrl ?? null;
  const footerLinkUrl: string | null = card.headerUrl || hdr?.openUrl || openUrl || null;
  const showSourceNote: boolean = shouldShowCardSourceAppNote(card);
  const hasFooter: boolean = Boolean(card.truncated || showSourceNote);
  return (
    <div className={`im-card${card.density === 'compact' ? ' is-compact' : ''}`} data-testid="im-card-view">
      {hdr ? (
        <div className={`im-card-hdr ${toneClass(hdr.tone)}`}>
          <div className="im-card-hdr-main">
            <div className="im-card-hdr-row">
              {headerLinkUrl ? (
                <a
                  href={headerLinkUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="im-card-title-link"
                  onClick={(e) => e.stopPropagation()}
                >
                  <span className="im-card-title">{cleanImPreviewText(hdr.title) || hdr.title}</span>
                  <ExternalLink className="im-card-title-ext" aria-hidden="true" />
                </a>
              ) : (
                <span className="im-card-title">{cleanImPreviewText(hdr.title) || hdr.title}</span>
              )}
              {card.streaming ? <span className="im-card-tag short tone-blue">更新中</span> : null}
              {hdr.tags?.map((tg, tIdx) => (
                <span key={tIdx} className={`im-card-tag short ${toneClass(tg.tone)}${tg.solid ? ' is-solid' : ''}`}>
                  {tg.text}
                </span>
              ))}
            </div>
            {hdr.subtitle ? <div className="im-card-sub">{cleanImPreviewText(hdr.subtitle)}</div> : null}
          </div>
        </div>
      ) : null}

      <div className="im-card-body">
        <CardBlocks blocks={card.blocks} ctx={{ renderImage, renderFile, renderRich }} />
      </div>

      {hasFooter ? (
        <div className="im-card-foot" data-testid="im-card-foot">
          <span className="im-card-foot-note">
            {card.truncated ? '卡片内容较长，已截断部分内容' : '部分交互仅在原应用可用'}
          </span>
          {footerLinkUrl ? (
            <a
              href={footerLinkUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="im-card-foot-link"
              onClick={(e) => e.stopPropagation()}
            >
              <span>{openExternalLabel || '在原应用打开'}</span>
              <ExternalLink aria-hidden="true" />
            </a>
          ) : null}
        </div>
      ) : null}
    </div>
  );
};

const SUMMARY_VARIANT_LABELS: Readonly<Record<ImSummaryCard['variant'], string>> = {
  link: '网页链接',
  doc: '云文档',
  share_chat: '群名片',
  share_user: '联系人名片',
  forward: '聊天记录',
};

const DOC_TYPE_SUBTITLES: Readonly<Record<string, string>> = {
  doc: '云文档',
  docx: '云文档',
  sheet: '电子表格',
  bitable: '多维表格',
  wiki: '知识库',
  slides: '演示文稿',
  mindnote: '思维笔记',
  file: '云文件',
};

function summaryIconComponent(card: ImSummaryCard): React.ComponentType<{ className?: string }> {
  if (card.variant === 'share_chat') return Users;
  if (card.variant === 'share_user') return UserRound;
  const dt = (card.docType ?? '').toLowerCase();
  if (dt === 'sheet') return FileSpreadsheet;
  if (dt === 'bitable') return Table2;
  if (dt === 'wiki') return BookOpen;
  if (dt === 'slides') return Presentation;
  if (dt === 'mindnote') return GitBranch;
  if (card.variant === 'doc' || dt === 'doc' || dt === 'docx' || dt === 'file') return FileText;
  return Link2;
}

const SummaryCoverImage: React.FC<{ imageId?: string; alt: string }> = React.memo(function SummaryCoverImage({
  imageId,
  alt,
}) {
  const blob = useImImageBlob(imageId, 'thumb', 0, { priority: IM_BLOB_PRIO.VISIBLE_CHAT });
  if (blob.status !== 'ok' || !blob.url) return null;
  return (
    <div className="im-sum-cover-wrap" data-testid="im-summary-cover">
      <img src={blob.url} alt={alt} className="im-sum-cover" loading="lazy" decoding="async" />
    </div>
  );
});

const SummaryIconImage: React.FC<{ imageId?: string; fallback: React.ReactNode }> = React.memo(function SummaryIconImage({
  imageId,
  fallback,
}) {
  const blob = useImImageBlob(imageId, 'thumb', 0, { priority: IM_BLOB_PRIO.VISIBLE_CHAT });
  if (blob.status === 'ok' && blob.url) {
    return <img src={blob.url} alt="" className="im-sum-ico-img" decoding="async" />;
  }
  return <>{fallback}</>;
});

export const ImSummaryCardView: React.FC<{
  card: ImSummaryCard;
  onOpenForward?: () => void;
  renderCover?: (card: ImSummaryCard) => React.ReactNode;
}> = ({ card, onOpenForward, renderCover }) => {
  const [openPreview, setOpenPreview] = useState<boolean>(false);
  const previews = card.previews ?? [];

  if (card.variant === 'forward') {
    const canOpenModal: boolean = Boolean(onOpenForward);
    const shown = !canOpenModal && openPreview ? previews : previews.slice(0, 4);
    const metaText: string =
      card.subtitle || (card.count && card.count > 0 ? `共 ${card.count} 条聊天记录` : '');
    const mainBody = (
      <>
        <div className="im-fwd-head">
          <div className="im-fwd-title">{cleanImPreviewText(card.title) || card.title}</div>
          {!canOpenModal && card.url ? <ExternalLink className="im-sum-ext" aria-hidden="true" /> : null}
        </div>
        {shown.length > 0 ? (
          <div className="im-fwd-previews">
            {shown.map((line, idx) => (
              <div key={idx} className="im-fwd-line">
                {line.sender ? <span className="im-fwd-who">{line.sender}：</span> : null}
                <span className="im-fwd-txt">{cleanImPreviewText(line.text)}</span>
              </div>
            ))}
          </div>
        ) : metaText ? (
          <div className="im-fwd-meta">{cleanImPreviewText(metaText)}</div>
        ) : null}
      </>
    );
    if (canOpenModal) {
      return (
        <div className="im-sum-card is-forward is-interactive" data-testid="im-summary-card">
          <button
            type="button"
            className="im-fwd-trigger"
            data-testid="im-forward-card-open"
            onClick={(e) => {
              e.stopPropagation();
              onOpenForward?.();
            }}
          >
            <div className="im-fwd-body">{mainBody}</div>
            <div className="im-fwd-foot">
              <span className="im-fwd-count">{metaText || '聊天记录'}</span>
              <span className="im-fwd-more-hint short">
                <span>查看详情</span>
                <ChevronRight aria-hidden="true" />
              </span>
            </div>
          </button>
        </div>
      );
    }
    const hasFoot: boolean = previews.length > 4 || Boolean(metaText && shown.length > 0);
    return (
      <div className="im-sum-card is-forward" data-testid="im-summary-card">
        {card.url ? (
          <a
            href={card.url}
            target="_blank"
            rel="noopener noreferrer"
            className="im-fwd-link"
            onClick={(e) => e.stopPropagation()}
          >
            {mainBody}
          </a>
        ) : (
          <div className="im-fwd-body">{mainBody}</div>
        )}
        {hasFoot ? (
          <div className="im-fwd-foot">
            {metaText ? <span className="im-fwd-count">{metaText}</span> : <span />}
            {previews.length > 4 ? (
              <button
                type="button"
                className="im-sum-more"
                onClick={(e) => {
                  e.stopPropagation();
                  setOpenPreview((v) => !v);
                }}
              >
                {openPreview ? '收起记录' : `展开全部 ${previews.length} 条`}
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
    );
  }

  const Icon = summaryIconComponent(card);
  const dt = (card.docType ?? '').toLowerCase();
  const subText: string = card.subtitle || DOC_TYPE_SUBTITLES[dt] || SUMMARY_VARIANT_LABELS[card.variant];
  const customCover = renderCover ? renderCover(card) : null;

  const head = (
    <>
      {customCover ?? (card.knownCoverId ? <SummaryCoverImage imageId={card.knownCoverId} alt={card.title} /> : null)}
      <div className="im-sum-head">
        <span className={`im-sum-ico${dt ? ` is-doc-${dt}` : ''}`} aria-hidden="true">
          {card.knownIconId ? <SummaryIconImage imageId={card.knownIconId} fallback={<Icon />} /> : <Icon />}
        </span>
        <div className="im-sum-meta">
          <div className="im-sum-title">{cleanImPreviewText(card.title) || card.title}</div>
          <div className="im-sum-sub">{cleanImPreviewText(subText) || subText}</div>
        </div>
        {card.url ? <ExternalLink className="im-sum-ext" aria-hidden="true" /> : null}
      </div>
    </>
  );

  return (
    <div className={`im-sum-card${dt ? ` is-doc-${dt}` : ''}`} data-testid="im-summary-card">
      {card.url ? (
        <a
          href={card.url}
          target="_blank"
          rel="noopener noreferrer"
          className="im-sum-link"
          onClick={(e) => e.stopPropagation()}
        >
          {head}
        </a>
      ) : (
        head
      )}
      {previews.length > 0 ? (
        <div className="im-sum-preview">
          {(openPreview ? previews : previews.slice(0, 3)).map((line, idx) => (
            <div key={idx} className="im-sum-line">
              {line.sender ? `${line.sender}：` : ''}
              {cleanImPreviewText(line.text)}
            </div>
          ))}
          {previews.length > 3 ? (
            <button
              type="button"
              className="im-sum-more"
              onClick={(e) => {
                e.stopPropagation();
                setOpenPreview((v) => !v);
              }}
            >
              {openPreview ? '收起记录' : `展开全部 ${previews.length} 条`}
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
};
