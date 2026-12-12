/* 命中的字标出来（搜索页、⌘K 共用）：几个词各自都标，重叠的并成一段（shared/search.ts markParts）。用品牌色淡底，橙色只说等你和可能卡住（docs/ui.md 2.2） */
import React from 'react';
import { markParts, type SearchTerm } from '@shared/search';

export const Marked: React.FC<{ text: string; terms: readonly SearchTerm[] }> = ({ text, terms }) => (
  <>
    {markParts(text, terms).map(([part, hit]: [string, boolean], i: number) => (hit ? <mark key={i} className="a-hit">{part}</mark> : <React.Fragment key={i}>{part}</React.Fragment>))}
  </>
);
