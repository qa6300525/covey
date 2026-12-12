/**
 * 语音波形播放 + 平台自带转写展开 & 视频封面 + 不超过 20 MiB 走 ?inline=1 行内播放：
 * - 语音全局单实例互斥播放，按时长自适应宽度与 18 柱可点寻址波形，只展示消息自带转写文字（绝不调转写写接口）；
 * - 视频优先复用宿主补齐的 coverImageId，缺封面可按需拉 coverKey，<= 20 MiB 且服务端标 playable 时行内 <video> 播放，
 *   超 20 MiB 或不支持行内播放时清晰标出大小并提供下载或原应用打开。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ChevronDown,
  ChevronUp,
  Download,
  FileText,
  Film,
  Loader2,
  Pause,
  Play,
  Volume2,
} from 'lucide-react';
import { IM_BLOB_PRIO, useImImageBlob } from './imMediaBlob';
import {
  buildInlineMediaUrl,
  canPlayMediaInline,
  fitVideoCoverBox,
  formatAttachmentSize,
  formatMediaDuration,
  IM_INLINE_MEDIA_MAX_BYTES,
  type ImAttachment,
  type ImMediaFile,
  type ImMediaImage,
} from './imChat';

let activeAudioElement: HTMLAudioElement | null = null;

function claimSingleAudio(el: HTMLAudioElement): void {
  if (activeAudioElement && activeAudioElement !== el) {
    try {
      activeAudioElement.pause();
    } catch {
      // 忽略暂停异常
    }
  }
  activeAudioElement = el;
}

/** 由附件标识生成稳定伪随机波形高度（0.28..1.0），保证重渲染不跳动 */
function buildWaveformBars(seedText: string, count = 18): number[] {
  let h = 2166136261;
  for (let i = 0; i < seedText.length; i += 1) {
    h ^= seedText.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  const bars: number[] = [];
  for (let i = 0; i < count; i += 1) {
    h ^= i + 17;
    h = Math.imul(h, 16777619);
    const norm = ((h >>> 0) % 100) / 100;
    const envelope = Math.sin(((i + 0.5) / count) * Math.PI);
    bars.push(Number((0.28 + (0.25 + 0.75 * envelope) * (0.35 + 0.65 * norm)).toFixed(2)));
  }
  return bars;
}

export interface ImAudioBubbleProps {
  att: ImAttachment;
  chatId: string;
  msgId: string;
  canPlay: boolean;
  resolvePlayable: (
    chatId: string,
    msgId: string,
    att: ImAttachment,
    kind: 'audio' | 'media',
  ) => Promise<{ file?: ImMediaFile; reason?: string }>;
}

export const ImAudioBubble: React.FC<ImAudioBubbleProps> = React.memo(function ImAudioBubble({
  att,
  chatId,
  msgId,
  canPlay,
  resolvePlayable,
}) {
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const [srcUrl, setSrcUrl] = useState<string>('');
  const [loading, setLoading] = useState<boolean>(false);
  const [playing, setPlaying] = useState<boolean>(false);
  const [progress, setProgress] = useState<number>(0);
  const [errorText, setErrorText] = useState<string>('');
  const [showTranscript, setShowTranscript] = useState<boolean>(false);

  const bars = useMemo(
    () => buildWaveformBars(`${msgId}:${att.resourceKey ?? att.name}:${att.durationSec ?? 0}`),
    [att.durationSec, att.name, att.resourceKey, msgId],
  );
  const durLabel: string = formatMediaDuration(att.durationSec, 'audio') || '语音';
  const stripWidth: number = Math.min(252, Math.max(152, 132 + Math.round((att.durationSec ?? 6) * 4)));
  const playableNow: boolean = Boolean(canPlay && att.resourceKey);

  useEffect(() => {
    const el = audioRef.current;
    return () => {
      if (el && activeAudioElement === el) activeAudioElement = null;
    };
  }, []);

  const togglePlay = useCallback(async (): Promise<void> => {
    if (!playableNow || loading) return;
    setErrorText('');
    const el = audioRef.current;
    if (el && srcUrl) {
      if (!el.paused) {
        el.pause();
        return;
      }
      claimSingleAudio(el);
      try {
        await el.play();
      } catch {
        setErrorText('浏览器没能开始播放，请再点一次');
      }
      return;
    }
    setLoading(true);
    const res = await resolvePlayable(chatId, msgId, att, 'audio');
    setLoading(false);
    if (!res.file) {
      setErrorText(res.reason || '语音没取到');
      return;
    }
    const url = buildInlineMediaUrl(res.file.fileId);
    setSrcUrl(url);
    window.requestAnimationFrame(() => {
      const target = audioRef.current;
      if (!target) return;
      target.src = url;
      claimSingleAudio(target);
      void target.play().catch(() => {
        setErrorText('语音加载好了，再点一下开始播放');
      });
    });
  }, [att, chatId, loading, msgId, playableNow, resolvePlayable, srcUrl]);

  const seekToRatio = (ratio: number): void => {
    const el = audioRef.current;
    if (!el || !Number.isFinite(el.duration) || el.duration <= 0) return;
    el.currentTime = Math.max(0, Math.min(el.duration, el.duration * ratio));
    setProgress(ratio);
  };

  return (
    <div className="im-audio-wrap" data-testid="im-audio-player" onClick={(e) => e.stopPropagation()}>
      <div className={`im-audio-strip${playing ? ' is-playing' : ''}`} style={{ width: `${stripWidth}px` }}>
        <button
          type="button"
          className="im-audio-play"
          disabled={!playableNow || loading}
          aria-label={playing ? '暂停语音' : playableNow ? '播放语音' : '当前插件不支持直接播放语音'}
          title={playableNow ? (playing ? '暂停语音' : '播放语音') : '请在原应用收听语音'}
          data-testid="im-audio-play-btn"
          onClick={() => void togglePlay()}
        >
          {loading ? (
            <Loader2 className="im-spin" aria-hidden="true" />
          ) : playing ? (
            <Pause aria-hidden="true" />
          ) : playableNow ? (
            <Play aria-hidden="true" />
          ) : (
            <Volume2 aria-hidden="true" />
          )}
        </button>

        <div
          className="im-audio-wave"
          role="slider"
          aria-label="语音播放进度"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(progress * 100)}
          tabIndex={srcUrl ? 0 : -1}
          onClick={(e) => {
            if (!srcUrl) {
              void togglePlay();
              return;
            }
            const rect = e.currentTarget.getBoundingClientRect();
            if (rect.width > 0) seekToRatio((e.clientX - rect.left) / rect.width);
          }}
        >
          {bars.map((amp, idx) => {
            const filled = (idx + 0.5) / bars.length <= progress;
            return (
              <span
                key={idx}
                className={`im-audio-bar${filled ? ' is-filled' : ''}`}
                style={{ height: `${Math.max(4, Math.round(amp * 20))}px` }}
              />
            );
          })}
        </div>

        <span className="im-audio-dur short">{durLabel}</span>
      </div>

      <audio
        ref={audioRef}
        preload="none"
        className="im-hidden-input"
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onEnded={() => {
          setPlaying(false);
          setProgress(0);
        }}
        onTimeUpdate={(e) => {
          const el = e.currentTarget;
          if (Number.isFinite(el.duration) && el.duration > 0) {
            setProgress(Math.min(1, Math.max(0, el.currentTime / el.duration)));
          }
        }}
        onError={() => {
          setPlaying(false);
          setErrorText('浏览器无法解码这段语音格式，请到原应用收听');
        }}
      />

      {errorText ? <div className="im-media-err">{errorText}</div> : null}

      {att.transcript ? (
        <div className="im-audio-tr-wrap" data-testid="im-audio-transcript-wrap">
          <button
            type="button"
            className="im-audio-tr-toggle"
            aria-expanded={showTranscript}
            data-testid="im-audio-transcript-toggle"
            onClick={() => setShowTranscript((v) => !v)}
          >
            <FileText aria-hidden="true" />
            <span>{showTranscript ? '收起转写' : '展开转写'}</span>
            {showTranscript ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}
          </button>
          {showTranscript ? (
            <div className="im-audio-tr-body" data-testid="im-audio-transcript">
              {att.transcript}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
});

export interface ImVideoBubbleProps {
  att: ImAttachment;
  chatId: string;
  msgId: string;
  canSeeImages: boolean;
  canDownloadFiles: boolean;
  fetchCoverImage?: (
    chatId: string,
    msgId: string,
    coverKey: string,
  ) => Promise<{ image?: ImMediaImage; reason?: string }>;
  resolvePlayable: (
    chatId: string,
    msgId: string,
    att: ImAttachment,
    kind: 'audio' | 'media',
  ) => Promise<{ file?: ImMediaFile; reason?: string }>;
  onDownloadFile?: () => void;
}

export const ImVideoBubble: React.FC<ImVideoBubbleProps> = React.memo(function ImVideoBubble({
  att,
  chatId,
  msgId,
  canSeeImages,
  canDownloadFiles,
  fetchCoverImage,
  resolvePlayable,
  onDownloadFile,
}) {
  const [resolvedCoverId, setResolvedCoverId] = useState<string>('');
  const [videoUrl, setVideoUrl] = useState<string>('');
  const [loading, setLoading] = useState<boolean>(false);
  const [notice, setNotice] = useState<string>('');
  const coverId: string | undefined = att.coverImageId || resolvedCoverId || undefined;
  const coverBlob = useImImageBlob(coverId, 'thumb', 0, { priority: IM_BLOB_PRIO.VISIBLE_CHAT });

  useEffect(() => {
    if (coverId || !canSeeImages || !att.coverKey || !fetchCoverImage) return undefined;
    let alive = true;
    void fetchCoverImage(chatId, msgId, att.coverKey).then((res) => {
      if (alive && res.image?.id) setResolvedCoverId(res.image.id);
    });
    return () => {
      alive = false;
    };
  }, [att.coverKey, canSeeImages, chatId, coverId, fetchCoverImage, msgId]);

  const box = fitVideoCoverBox(att.coverWidth || att.width, att.coverHeight || att.height);
  const overLimit: boolean = Boolean(att.sizeBytes !== undefined && att.sizeBytes > IM_INLINE_MEDIA_MAX_BYTES);
  const canTryInline: boolean = Boolean(!overLimit && canDownloadFiles && att.resourceKey);
  const durLabel: string = formatMediaDuration(att.durationSec, 'video');
  const sizeLabel: string = att.sizeBytes ? formatAttachmentSize(att.sizeBytes) : '';

  const startPlay = async (): Promise<void> => {
    if (!canTryInline || loading) return;
    setNotice('');
    setLoading(true);
    const res = await resolvePlayable(chatId, msgId, att, 'media');
    setLoading(false);
    if (!res.file) {
      setNotice(res.reason || '视频没取到');
      return;
    }
    if (!canPlayMediaInline(res.file.size, res.file.playable)) {
      const sz = res.file.size > IM_INLINE_MEDIA_MAX_BYTES ? `（${formatAttachmentSize(res.file.size)}，超过 20 MB）` : '';
      setNotice(`该视频不支持行内播放${sz}，可下载查看`);
      return;
    }
    setVideoUrl(buildInlineMediaUrl(res.file.fileId));
  };

  if (videoUrl) {
    return (
      <div
        className="im-video-wrap is-playing"
        style={{ width: `${box.width}px` }}
        data-testid="im-video-player"
        onClick={(e) => e.stopPropagation()}
      >
        <video
          src={videoUrl}
          poster={coverBlob.url || undefined}
          controls
          autoPlay
          playsInline
          preload="metadata"
          className="im-video-el"
          data-testid="im-video-inline-el"
          style={{ aspectRatio: `${box.width} / ${box.height}` }}
          onError={() => {
            setVideoUrl('');
            setNotice('浏览器无法行内播放该视频，可点击下载查看');
          }}
        />
      </div>
    );
  }

  return (
    <div
      className="im-video-wrap"
      style={{ width: `${box.width}px` }}
      data-testid="im-video-player"
      onClick={(e) => e.stopPropagation()}
    >
      <div
        className="im-video-cover"
        style={{ aspectRatio: `${box.width} / ${box.height}` }}
      >
        {coverBlob.status === 'ok' && coverBlob.url ? (
          <img src={coverBlob.url} alt={att.name || '视频封面'} className="im-video-poster" loading="lazy" />
        ) : (
          <div className="im-video-poster-fb" aria-hidden="true">
            <Film />
          </div>
        )}

        <button
          type="button"
          className="im-video-play-btn"
          disabled={!canTryInline || loading}
          aria-label={overLimit ? '视频超过 20 MB，请下载查看' : '播放视频'}
          title={overLimit ? '视频超过 20 MB，不支持行内播放' : canTryInline ? '行内播放视频' : '请在原应用查看视频'}
          data-testid="im-video-play-btn"
          onClick={() => void startPlay()}
        >
          {loading ? <Loader2 className="im-spin" aria-hidden="true" /> : <Play aria-hidden="true" />}
        </button>

        {durLabel || sizeLabel ? (
          <div className="im-video-meta short">
            {durLabel ? <span>{durLabel}</span> : null}
            {durLabel && sizeLabel ? <span>·</span> : null}
            {sizeLabel ? <span>{sizeLabel}</span> : null}
          </div>
        ) : null}
      </div>

      {overLimit || notice ? (
        <div className="im-video-foot">
          <span className="im-video-note">
            {notice || `视频超过 20 MB（${sizeLabel}），不支持行内播放`}
          </span>
          {canDownloadFiles && onDownloadFile ? (
            <button type="button" className="im-send-act" onClick={onDownloadFile}>
              <Download aria-hidden="true" />
              <span>下载</span>
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
});
