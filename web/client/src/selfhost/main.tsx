// 自托管构建的入口（client/selfhost/index.html 引它）：垫片的 AppContainer、ErrorRender，路径从根起；里面的部分和挂载与妙搭共用（mountApp.tsx）
import { BrowserRouter } from 'react-router-dom';

import { AppContainer } from './AppContainer';
import { ErrorRender } from './ErrorRender';
import './index.css';
import { AppBody, mountApp } from '../mountApp';

mountApp(
  // 同妙搭的入口（client/src/index.tsx）：导航不放进 startTransition，点了就提交新壳（T1081）
  <BrowserRouter basename="/" useTransitions={false}>
    <AppContainer defaultTheme="light">
      <AppBody ErrorRender={ErrorRender} />
    </AppContainer>
  </BrowserRouter>,
);
