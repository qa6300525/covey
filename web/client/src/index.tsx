// 妙搭构建的入口（client/index.html 引它）：平台的 AppContainer、ErrorRender，平台给的 basename；里面的部分和挂载与自托管共用（mountApp.tsx）
import { BrowserRouter } from 'react-router-dom';

import { AppContainer } from '@lark-apaas/client-toolkit/components/AppContainer';
import { ErrorRender } from '@lark-apaas/client-toolkit/components/ErrorRender';

import './index.css';
import { AppBody, mountApp } from './mountApp';

const CLIENT_BASE_PATH = process.env.CLIENT_BASE_PATH || '/';

mountApp(
  // 导航不放进 startTransition（T1081）：react-router 默认把切页包成过渡，点了以后旧页面一直留着、高亮也不变，直到新页面整页渲染完。
  // 关掉以后切页马上提交新壳（新页面由分段取数、虚拟列表、保活池保证首帧快），点了就有反馈
  <BrowserRouter basename={CLIENT_BASE_PATH} useTransitions={false}>
    <AppContainer defaultTheme="light" disableToaster>
      <AppBody ErrorRender={ErrorRender} />
    </AppContainer>
  </BrowserRouter>,
);
