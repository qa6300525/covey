import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronDown, ChevronRight } from 'lucide-react';
import type { SettingsProjectMemoryHealth } from '@shared/api.interface';
import {
  summarizeProjectMemoryHealth,
  type ProjectMemoryHealthRow,
  type ProjectMemoryHealthView,
} from './projectMemoryHealth';
import './project-memory-health.css';

const HealthRow: React.FC<{ row: ProjectMemoryHealthRow }> = ({ row }) => (
  <Link to={row.href} className="pmh-row" data-testid={`pmh-row-${row.kind}`}>
    <span className={`pmh-badge is-${row.kind}`}>{row.badge}</span>
    <span className="pmh-row-body">
      <span className="pmh-name">{row.name}</span>
      <span className="pmh-detail">{row.detail}</span>
    </span>
    <ChevronRight className="pmh-go" aria-hidden="true" />
  </Link>
);

/**
 * B5：专项记忆水位只读诊断卡（数据来自 settings.project_memory_health）。
 * - 设置页（showWhenOk=true）：常驻展示正常态或提醒态。
 * - 专项一览页（showWhenOk=false）：仅当存在超水位或待归档项时展示，点击条目直达对应专项。
 */
export const ProjectMemoryHealthCard: React.FC<{
  health?: SettingsProjectMemoryHealth | null;
  showWhenOk?: boolean;
  className?: string;
}> = ({ health, showWhenOk = true, className = '' }) => {
  const view: ProjectMemoryHealthView | null = summarizeProjectMemoryHealth(health);
  const [expanded, setExpanded] = useState<boolean | null>(null);
  if (!view) return null;
  if (!showWhenOk && view.tone === 'ok') return null;

  const isOpen: boolean = expanded ?? view.tone === 'warn';
  const rows: ProjectMemoryHealthRow[] = [...view.overRows, ...view.archiveRows];

  return (
    <section
      className={`pmh-card is-${view.tone}${className ? ` ${className}` : ''}`}
      data-testid="project-memory-health"
      data-tone={view.tone}
      aria-label="专项记忆水位"
    >
      <button
        type="button"
        className="pmh-head"
        data-testid="project-memory-health-toggle"
        aria-expanded={isOpen}
        onClick={() => setExpanded(!isOpen)}
      >
        <span className={`pmh-dot is-${view.tone}`} aria-hidden="true" />
        <span className="pmh-head-text">
          <span className="pmh-title">{view.headline}</span>
          <span className="pmh-sub">{view.summary}</span>
        </span>
        {isOpen ? <ChevronDown className="pmh-chev" aria-hidden="true" /> : <ChevronRight className="pmh-chev" aria-hidden="true" />}
      </button>
      {isOpen ? (
        <div className="pmh-body" data-testid="project-memory-health-body">
          {rows.length ? (
            <div className="pmh-list">
              {rows.map((row) => (
                <HealthRow key={`${row.kind}:${row.projectId}`} row={row} />
              ))}
            </div>
          ) : null}
          <p className="pmh-note">{view.thresholdNote}</p>
        </div>
      ) : null}
    </section>
  );
};
