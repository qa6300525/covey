declare module '*.css';

/** 构建期常量：自托管构建（vite.selfhost.config.ts）是 true，妙搭构建（vite.config.ts）是 false，打包时换成字面量、死分支摇掉 */
declare const __SELFHOST__: boolean;

/** 自托管的「已登录的浏览器」面板（Settings.tsx 只在 __SELFHOST__ 时懒加载它）。一键部署不推 client/src/selfhost/（deploy.py 的
 *  OVERLAY_EXCLUDE），妙搭应用仓库里没有这个文件，这里给类型检查一个兜底；文件在的时候（本仓库）TypeScript 用真文件，不看这里 */
declare module '@client/src/selfhost/SessionsPanel' {
  const SessionsPanel: import('react').FC;
  export default SessionsPanel;
}

// Type declarations for importing static assets
declare module '*.png' {
  const value: string;
  export default value;
}

declare module '*.svg' {
  const value: string;
  export default value;
}

declare module '*.jpg' {
  const value: string;
  export default value;
}

declare module '*.jpeg' {
  const value: string;
  export default value;
}

declare module '*.gif' {
  const value: string;
  export default value;
}

declare module '*.webp' {
  const value: string;
  export default value;
}

declare module '*.ico' {
  const value: string;
  export default value;
}

declare module '*.json' {
  const value: any;
  export default value;
}

declare module '*.md' {
  const value: string;
  export default value;
}

declare module '*.csv' {
  const value: string;
  export default value;
}

declare namespace React {
  export interface CSSProperties {
    [key: `--${string}`]: string | number | undefined;
  }
}
