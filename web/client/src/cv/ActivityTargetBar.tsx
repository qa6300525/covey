import React, { useCallback, useMemo, useState } from 'react';
import { Check, ChevronDown } from 'lucide-react';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { RouteCloseGuard } from '@/components/ui/portal';
import { leadName } from './room';
import { mentionInfo } from './collab';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { selectProjectStatus } from './topicSelectors';

export interface ActivityTargetOption {
  key: string;
  kind: 'butler' | 'lead' | 'topic';
  label: string;
  shortLabel: string;
  chipLabel: string;
  avatar?: string;
  number?: number | null;
}

/** 从快照构造全部动态底栏可选发话对象（管家、活跃专项负责人、最近独立话题） */
export function buildActivityTargetOptions(
  snap: SnapshotResponse | undefined,
  butlerKey: string | null,
): { quick: ActivityTargetOption[]; all: ActivityTargetOption[] } {
  const all: ActivityTargetOption[] = [];
  const quick: ActivityTargetOption[] = [];
  const seen = new Set<string>();
  const add = (opt: ActivityTargetOption, toQuick = false): void => {
    if (!opt.key || seen.has(opt.key)) return;
    seen.add(opt.key);
    all.push(opt);
    if (toQuick) quick.push(opt);
  };
  if (butlerKey) {
    add({ key: butlerKey, kind: 'butler', label: '管家', shortLabel: '管家', chipLabel: '管家', avatar: 'butler' }, true);
  }
  const activeProjs: SnapshotProject[] = [...(snap?.projects ?? [])]
    .filter((p: SnapshotProject) => {
      if (!p.lead_topic_key) return false;
      const st = selectProjectStatus(p);
      return !st.finished && !st.cancelled && !st.folded && !st.ownerStopped;
    })
    .sort((a: SnapshotProject, b: SnapshotProject) => b.updated_at - a.updated_at);
  activeProjs.forEach((p: SnapshotProject, idx: number) => {
    if (!p.lead_topic_key) return;
    const pickTitle: string = p.title.length > 10 ? `${p.title.slice(0, 10)}…` : p.title;
    const chipTitle: string = p.title.length > 8 ? `${p.title.slice(0, 8)}…` : p.title;
    add(
      {
        key: p.lead_topic_key,
        kind: 'lead',
        label: leadName(p.title),
        shortLabel: `${pickTitle}负责人`,
        chipLabel: chipTitle,
        avatar: p.avatar,
      },
      idx < 2,
    );
  });
  const looseTopics: SnapshotTopic[] = [...(snap?.topics ?? [])]
    .filter((t: SnapshotTopic) => t.kind === 'topic' && !t.chat)
    .sort((a: SnapshotTopic, b: SnapshotTopic) => b.updated_at - a.updated_at);
  looseTopics.slice(0, 12).forEach((t: SnapshotTopic, idx: number) => {
    const code: string = t.number ? `T${t.number}` : t.title.slice(0, 8);
    add(
      {
        key: t.key,
        kind: 'topic',
        label: t.number ? `T${t.number} ${t.title}` : t.title,
        shortLabel: code,
        chipLabel: code,
        number: t.number,
      },
      idx < 1 && !t.project_key,
    );
  });
  return { quick, all };
}

/** 全部动态底栏常驻「发给：@对象 ▾」快捷切换条 */
export const ActivityTargetBar: React.FC<{
  snap: SnapshotResponse | undefined;
  butlerKey: string | null;
  targetKey: string;
  onSelect: (key: string) => void;
}> = ({ snap, butlerKey, targetKey, onSelect }) => {
  const [open, setOpen] = useState<boolean>(false);
  const close = useCallback((): void => setOpen(false), []);
  const { quick, all } = useMemo(() => buildActivityTargetOptions(snap, butlerKey), [snap, butlerKey]);
  const current: ActivityTargetOption | undefined = useMemo(() => {
    const found: ActivityTargetOption | undefined = all.find((x: ActivityTargetOption) => x.key === targetKey);
    if (found) return found;
    // 若用户通过「回这句」切到了非活跃专项负责人或第 12 条之外的话题，按真实对象动态构造当前项，绝不静默回显成 @管家
    if (targetKey) {
      const info = mentionInfo(targetKey, snap, butlerKey);
      const shortRaw: string = info.kind === 'topic' && info.number ? `T${info.number}` : info.label;
      const shortLabel: string = shortRaw.length > 12 ? `${shortRaw.slice(0, 12)}…` : shortRaw;
      const chipLabel: string = shortRaw.length > 8 ? `${shortRaw.slice(0, 8)}…` : shortRaw;
      return {
        key: targetKey,
        kind: info.kind === 'model' ? 'topic' : info.kind,
        label: info.label,
        shortLabel,
        chipLabel,
        avatar: info.avatar,
        number: info.number,
      };
    }
    return quick[0];
  }, [all, quick, targetKey, snap, butlerKey]);
  const chips: ActivityTargetOption[] = useMemo(() => {
    if (!current) return quick;
    return quick.filter((x: ActivityTargetOption) => x.key !== current.key);
  }, [quick, current]);

  if (!current) return null;

  const butlerOpts: ActivityTargetOption[] = all.filter((x: ActivityTargetOption) => x.kind === 'butler');
  const leadOpts: ActivityTargetOption[] = all.filter((x: ActivityTargetOption) => x.kind === 'lead');
  const topicOpts: ActivityTargetOption[] = all.filter((x: ActivityTargetOption) => x.kind === 'topic');

  const pick = (k: string): void => {
    onSelect(k);
    setOpen(false);
  };

  return (
    <div className="act-target-bar" data-testid="activity-target-bar">
      <RouteCloseGuard open={open} onClose={close} />
      <span className="act-target-lead short">发给：</span>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger
          render={(
            <button
              type="button"
              className="act-target-pick"
              aria-haspopup="menu"
              aria-expanded={open}
              data-testid="activity-target-pick"
              title={`当前发给：@${current.label}（点击切换）`}
            />
          )}
        >
          <span className="act-target-pick-in">
            {current.kind === 'topic' ? (
              <TopicBadge number={current.number} />
            ) : (
              <RoleAvatar name={current.kind === 'butler' ? 'butler' : current.avatar} size={16} />
            )}
            <span className="act-target-pick-name">@{current.shortLabel}</span>
            <ChevronDown aria-hidden="true" />
          </span>
        </PopoverTrigger>
        <PopoverContent
          side="top"
          align="start"
          sideOffset={6}
          className="act-flt-menu w-[264px] p-1"
          role="menu"
          aria-label="选择发话对象"
          data-testid="activity-target-menu"
        >
          {butlerOpts.map((opt: ActivityTargetOption) => (
            <button key={opt.key} type="button" role="menuitem" className={`act-flt-opt${opt.key === current.key ? ' is-on' : ''}`} onClick={() => pick(opt.key)}>
              <RoleAvatar name="butler" size={18} />
              <span className="act-flt-opt-name">@{opt.label}</span>
              {opt.key === current.key ? <Check className="act-flt-opt-check" aria-hidden="true" /> : null}
            </button>
          ))}
          {leadOpts.length ? <div className="act-flt-sec">专项负责人</div> : null}
          {leadOpts.map((opt: ActivityTargetOption) => (
            <button key={opt.key} type="button" role="menuitem" className={`act-flt-opt${opt.key === current.key ? ' is-on' : ''}`} onClick={() => pick(opt.key)}>
              <RoleAvatar name={opt.avatar} size={18} />
              <span className="act-flt-opt-name">@{opt.label}</span>
              {opt.key === current.key ? <Check className="act-flt-opt-check" aria-hidden="true" /> : null}
            </button>
          ))}
          {topicOpts.length ? <div className="act-flt-sec">最近话题</div> : null}
          {topicOpts.map((opt: ActivityTargetOption) => (
            <button key={opt.key} type="button" role="menuitem" className={`act-flt-opt${opt.key === current.key ? ' is-on' : ''}`} onClick={() => pick(opt.key)}>
              <TopicBadge number={opt.number} />
              <span className="act-flt-opt-name">{opt.label}</span>
              {opt.key === current.key ? <Check className="act-flt-opt-check" aria-hidden="true" /> : null}
            </button>
          ))}
        </PopoverContent>
      </Popover>
      <div className="act-target-chips" data-hscroll="">
        {chips.map((opt: ActivityTargetOption) => (
          <button
            key={opt.key}
            type="button"
            className="act-target-chip short"
            title={`切换到 @${opt.label}`}
            data-testid={`activity-target-chip-${opt.kind}`}
            onClick={() => onSelect(opt.key)}
          >
            <span className="act-target-chip-in">@{opt.chipLabel}</span>
          </button>
        ))}
      </div>
      <span className="act-target-note">发后按目标房间落位，不混入纯管家</span>
    </div>
  );
};
