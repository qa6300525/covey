/** 输入框的附件小卡与发送前图片标注钩子（从 Composer.tsx 拆出）。 */
import React, { Suspense, useEffect, useRef, useState } from 'react';
import { FileText, Pencil, RotateCw, X } from 'lucide-react';
import { ErrorBoundary } from 'react-error-boundary';
import { toast } from 'sonner';
import { UPLOAD_MAX_BYTES } from '@shared/api.interface';
import { blobOf, useAttachments, type Attachment } from './attachments';
import { fmtSize } from './composerText';
import { DraftLightbox } from './DraftLightbox';
import { ReuseThumbImg } from './TurnImages';

const ImageAnnotatorLazy = React.lazy(() => import('./ImageAnnotator.tsx').then((m) => ({ default: m.ImageAnnotator })));

/** 一个附件小卡：图片缩略图、文件图标 + 名字 + 大小；传的时候有进度，失败能重试，图片能裁切标注，随时能删 */
const Chip: React.FC<{ a: Attachment; onRemove: () => void; onRetry: () => void; onOpen: () => void; onEdit?: () => void }> = ({ a, onRemove, onRetry, onOpen, onEdit }) => (
  <div className={`cp-att${a.phase === 'failed' ? ' bad' : ''}`} title={a.error ? `${a.name}：${a.error}` : a.name} data-testid="attachment">
    <button type="button" className="cp-open" onClick={onOpen} aria-label={`看 ${a.name}`} title={a.image ? '点开看大图' : blobOf(a.key) ? '在新标签页打开' : a.name}>
      {a.image && a.thumb ? (
        <img src={a.thumb} alt="" className="cp-thumb" />
      ) : a.image && a.reuseId ? (
        <ReuseThumbImg id={a.reuseId} className="cp-thumb" />
      ) : (
        <span className="cp-ficon"><FileText /></span>
      )}
    </button>
    <span className="cp-meta" onClick={onOpen} role="presentation">
      <span className="cp-name">{a.name}</span>
      <span className="cp-size">
        {a.phase === 'uploading' ? `传 ${Math.round(a.progress * 100)}%` : a.phase === 'failed' ? '没传上' : a.reuseId && !a.size ? '已保留原图' : fmtSize(a.size)}
      </span>
    </span>
    {onEdit ? (
      <button type="button" className="cp-x" onClick={onEdit} aria-label={`裁切或标注 ${a.name}`} title="裁切 / 标注 / 打码">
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

/**
 * 输入框的附件钩子：加号选文件、粘贴图片、拖入文件，以及附件小卡、看大图和发送前图片标注；
 * 需要禁传附件的场景传入 noFiles 提示语。
 */
export function useComposerFiles({ att, noFiles }: { att: ReturnType<typeof useAttachments>; noFiles: string }) {
  const [drag, setDrag] = useState<boolean>(false);
  const [viewing, setViewing] = useState<number | null>(null);
  const [editing, setEditing] = useState<{ url: string; name: string; replaceKey: string; cleanup: () => void } | null>(null);
  const editingCleanupRef = useRef<(() => void) | null>(null);
  const pick = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    editingCleanupRef.current = editing?.cleanup ?? null;
  }, [editing]);

  useEffect(() => () => {
    editingCleanupRef.current?.();
  }, []);

  const addFiles = (list: FileList | File[] | null | undefined): void => {
    if (!list || !Array.from(list).length) return;
    if (noFiles) {
      toast.message(noFiles);
      return;
    }
    const note: string = att.add(list);
    if (note) toast.message(note);
  };
  const closeEditing = (): void => {
    setEditing((cur) => {
      cur?.cleanup();
      return null;
    });
  };
  const editImageChip = (a: Attachment): void => {
    if (noFiles) {
      toast.message(noFiles);
      return;
    }
    const f: File | undefined = blobOf(a.key);
    if (!f) {
      toast.message('页面已刷新，原图不可编辑；重新粘贴或上传即可裁切标注');
      return;
    }
    const url = URL.createObjectURL(f);
    setEditing((cur) => {
      cur?.cleanup();
      return { url, name: a.name, replaceKey: a.key, cleanup: () => URL.revokeObjectURL(url) };
    });
  };
  const onPaste = (e: React.ClipboardEvent<HTMLTextAreaElement>): void => {
    const files: File[] = Array.from(e.clipboardData?.files ?? []);
    if (!files.length) return;
    e.preventDefault();
    addFiles(files);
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
    } else if (a.reuseId) {
      toast.message('已保留原图，发送后将随本条消息一起附带');
    } else toast.message('页面已刷新，本地预览不可用，发送后仍会附带此文件');
  };
  const chips = (att.items.length || editing) ? (
    <>
      {att.items.length ? (
        <div className="cp-atts">
          {att.items.map((a: Attachment) => (
            <Chip
              key={a.key}
              a={a}
              onRemove={() => att.remove(a.key)}
              onRetry={() => att.retry(a.key)}
              onOpen={() => openChip(a)}
              onEdit={!noFiles && a.image && blobOf(a.key) ? () => editImageChip(a) : undefined}
            />
          ))}
          {viewing !== null && images[viewing] ? <DraftLightbox items={images} at={viewing} onAt={setViewing} onClose={() => setViewing(null)} /> : null}
        </div>
      ) : null}
      {editing ? (
        <ErrorBoundary
          fallback={null}
          onError={() => {
            closeEditing();
            toast.message('图片标注组件加载失败，请刷新页面后重试');
          }}
        >
          <Suspense fallback={null}>
            <ImageAnnotatorLazy
              imageUrl={editing.url}
              filename={editing.name}
              onCancel={closeEditing}
              onConfirm={(file: File) => {
                if (noFiles) {
                  closeEditing();
                  toast.message(noFiles);
                  return;
                }
                if (!file.size || file.size > UPLOAD_MAX_BYTES) {
                  toast.message(
                    file.size > UPLOAD_MAX_BYTES
                      ? `标注后的图片超过 ${UPLOAD_MAX_BYTES / 1024 / 1024} MB 上限，已保留原图；可先裁切缩小后再保存`
                      : '标注导出为空文件，已保留原图',
                  );
                  return;
                }
                const oldKey = editing.replaceKey;
                closeEditing();
                att.remove(oldKey);
                addFiles([file]);
              }}
            />
          </Suspense>
        </ErrorBoundary>
      ) : null}
    </>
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
  return { drag, pick, addFiles, onPaste, dropProps, chips, fileInput };
}
