/** 轻量产物文件类型图标组件（零重依赖，供 WorkTabBar、SplitChrome、AnswerFoot、TopicOverview 与产物阅读器共用） */
import React from 'react';
import { FileCode2, FileDiff, FileImage, FileJson, FileText, ScrollText } from 'lucide-react';
import { artifactIconKind, type ArtifactIconKind } from './artifactModel';

export const ArtifactFileIcon: React.FC<{ name: string; ext?: string; className?: string }> = ({
  name,
  ext,
  className,
}) => {
  const kind: ArtifactIconKind = artifactIconKind(name, ext);
  switch (kind) {
    case 'diff':
      return <FileDiff className={className} strokeWidth={1.6} aria-hidden="true" />;
    case 'json':
      return <FileJson className={className} strokeWidth={1.6} aria-hidden="true" />;
    case 'log':
      return <ScrollText className={className} strokeWidth={1.6} aria-hidden="true" />;
    case 'image':
      return <FileImage className={className} strokeWidth={1.6} aria-hidden="true" />;
    case 'code':
      return <FileCode2 className={className} strokeWidth={1.6} aria-hidden="true" />;
    default:
      return <FileText className={className} strokeWidth={1.6} aria-hidden="true" />;
  }
};
