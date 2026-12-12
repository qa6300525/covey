/**
 * 单轮图解交互画布上下文：供 AgentTurn 提供给下层 RichBody，避免改动 Md.tsx 的 props 而击穿模块级 MD_CACHE。
 */
import React from 'react';
import type { TurnCanvas } from '@shared/api.interface';

export interface TurnCanvasContextValue {
  topicKey?: string;
  turnKey?: string;
  seq?: number;
  origSeq?: number;
  canvases?: readonly TurnCanvas[];
  readOnly?: boolean;
}

export const TurnCanvasCtx = React.createContext<TurnCanvasContextValue | null>(null);
