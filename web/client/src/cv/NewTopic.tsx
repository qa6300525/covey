import React, { useEffect } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useSettings } from '@client/src/hooks/use-workbench';
import { errorText } from '@client/src/lib/workbench-format';
import { Head } from './Shell';
import { pickWorkspace, summaryTags, useLaunchBox } from './launch';
import { Composer } from './Composer';
import { LaunchNote, LaunchPanel } from './LaunchPanel';
import { NEWLINE_KEY, SEND_KEY } from './composerText';
import './launch.css';

/** 新话题页：和飞书私聊里点「开始任务」一样，选好就直接开工。输入框和对话里的同一个（边写边渲染、放大、附件、草稿按本页存） */
const DRAFT_KEY = '__new_topic__';
const NewTopicPage: React.FC = () => {
  const [params] = useSearchParams();
  const box = useLaunchBox();
  const sq = useSettings();
  const wantedWs: string = (params.get('workspace') || '').trim();
  const appliedRef = React.useRef<string>('');
  useEffect(() => {
    if (!box || !wantedWs || appliedRef.current === wantedWs) return;
    if (box.data.workspaces.some((w) => w.name === wantedWs)) {
      appliedRef.current = wantedWs;
      box.edit((d, s) => pickWorkspace(d, s, wantedWs));
    }
  }, [box, wantedWs]);
  if (!box) {
    // 选项跟着设置一起来：还在读、没读到、Covey 真的没推，分开说（以前三种都写“更新 Covey 后就能用”）
    return (
      <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
        <Head title="新话题" />
        {sq.data === undefined && sq.isError ? (
          <div style={{ padding: 24 }}>
            <p className="t3" role="alert">开新话题的选项没读到：{errorText(sq.error)}</p>
            <button type="button" className="btn" style={{ marginTop: 10 }} onClick={() => void sq.refetch()}>重试</button>
          </div>
        ) : sq.data === undefined ? (
          <p className="t3" style={{ padding: 24 }}>读取中…</p>
        ) : (
          <p className="t3" style={{ padding: 24 }}>Covey 还没推开新话题的选项，更新 Covey 后这里就能用。</p>
        )}
      </div>
    );
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head title="新话题" />
      <div className="lx-page">
        <div className="lx-page-in">
          <p className="lx-sub">和飞书私聊里点「开始任务」一样：选好就直接开工</p>
          <div className="lx-newbox">
            <Composer
              topicKey={DRAFT_KEY}
              maxSeq={0}
              placeholder="写下要开的新话题：要做什么"
              launch={box}
              launchOnly
              extra={summaryTags(box.data, box.sel).join(' · ')}
              hint={`${SEND_KEY} 开始任务 · ${NEWLINE_KEY} 换行 · 可以粘贴截图、拖文件进来`}
            />
          </div>
          <div style={{ marginTop: 8 }}>
            <LaunchNote box={box} />
          </div>
          <LaunchPanel box={box} className="flat lx-cfg" />
        </div>
      </div>
    </div>
  );
};
export default NewTopicPage;
