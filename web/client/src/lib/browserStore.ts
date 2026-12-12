/** 这台浏览器的 localStorage；没有窗口（node 单测）或被禁用时是 null（T1171 合并：首屏快照和大厅已读位置原来各写一份） */
export const browserStore = (): Storage | null => {
  try {
    return typeof window === 'undefined' ? null : window.localStorage;
  } catch {
    return null;
  }
};
