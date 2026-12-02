import React, { useState } from 'react';
import { ChevronDown, ChevronRight, ExternalLink, FileText, Paperclip } from 'lucide-react';
import type { ArtifactItem } from '@shared/api.interface';
import { artifactFold, fileSize, type ArtifactFold as Fold } from './artifactList';
import { openFilePreview } from './filePreview';

/** 一轮的产物：默认收起，点开列出本轮产出文件；有本地路径直接弹出右侧文件预览抽屉，不再展示飞书云盘“上传中” */
export const ArtifactFold: React.FC<{ items: ArtifactItem[] | undefined }> = ({ items }) => {
  const fold: Fold | null = artifactFold(items);
  const [open, setOpen] = useState<boolean>(false);
  if (!fold || !items) return null;
  return (
    <div className={`afiles${open ? ' open' : ''}`} data-testid="artifacts">
      <button type="button" className="fold afiles-h" onClick={() => setOpen(!open)} aria-expanded={open}>
        {open ? <ChevronDown /> : <ChevronRight />}
        <Paperclip className="afiles-ic" />
        <span className="afiles-t">{fold.title}</span>
      </button>
      {open ? (
        <ul className="afiles-list">
          {items.filter((a: ArtifactItem) => !!a?.name).map((a: ArtifactItem, i: number) => (
            <li key={i}>
              <FileText className="afiles-fi" />
              {a.path ? (
                <button
                  type="button"
                  className="afiles-btn"
                  title={`预览 ${a.path}`}
                  onClick={() => openFilePreview({ path: a.path!, label: a.name })}
                >
                  <span className="afiles-n">{a.name}</span>
                </button>
              ) : a.link ? (
                <a href={a.link} target="_blank" rel="noreferrer" title={`在云空间打开 ${a.name}`}>
                  <span className="afiles-n">{a.name}</span>
                  <ExternalLink className="afiles-go" />
                </a>
              ) : (
                <span className="afiles-n">{a.name}</span>
              )}
              {a.size !== undefined ? <span className="afiles-sz">{fileSize(a.size)}</span> : null}
              {a.path && a.link ? (
                <a href={a.link} target="_blank" rel="noreferrer" className="afiles-cloud" title="在飞书云空间打开">
                  <ExternalLink className="afiles-go" />
                </a>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
};
