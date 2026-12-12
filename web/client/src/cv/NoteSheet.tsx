/**
 * 手机端（390px）飞书直连笔记半屏抽屉：
 * - 复用 cv/m/Sheet.tsx，默认 65dvh 半屏高度露出上方对话原文；按 Esc 不关（closeOnEscape={false}），点遮罩或往下拉才关；
 * - 默认打开暖石「精读」视图，支持一键展开至 92dvh 与滚顶下拉手势关闭，全部交互触控区 >= 44px。
 */
import React, { useEffect, useState } from 'react';
import type { NoteScope, SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { Sheet } from './m/Sheet';
import { NoteBody } from './NoteBody';
import './notes.css';

export interface NoteSheetProps {
  open: boolean;
  onClose: () => void;
  topic?: SnapshotTopic;
  topicKey?: string;
  topicTitle?: string;
  project?: SnapshotProject;
  projectKey?: string;
  fixedScope?: NoteScope;
  topicReadOnly?: boolean;
  noteReadOnly?: boolean;
  onInsertComposer?: (markdown: string) => void;
  onNavigateTopic?: (topicKey: string) => void;
}

export const NoteSheet: React.FC<NoteSheetProps> = ({
  open,
  onClose,
  topic,
  topicKey = '',
  topicTitle = '',
  project,
  projectKey = '',
  fixedScope,
  topicReadOnly = false,
  noteReadOnly = false,
  onInsertComposer,
  onNavigateTopic,
}) => {
  const [expanded, setExpanded] = useState<boolean>(false);

  useEffect(() => {
    if (!open) setExpanded(false);
  }, [open, topicKey, projectKey]);

  return (
    <Sheet
      open={open}
      onClose={onClose}
      className={expanded ? 'note-msheet is-tall' : 'note-msheet'}
      scrimClassName="note-mscrim"
      closeOnEscape={false}
    >
      <NoteBody
        topic={topic}
        topicKey={topicKey}
        topicTitle={topicTitle}
        project={project}
        projectKey={projectKey}
        fixedScope={fixedScope}
        topicReadOnly={topicReadOnly}
        noteReadOnly={noteReadOnly}
        mobile
        expanded={expanded}
        onToggleExpand={() => setExpanded((v: boolean) => !v)}
        onClose={onClose}
        onInsertComposer={onInsertComposer}
        onNavigateTopic={onNavigateTopic}
      />
    </Sheet>
  );
};
