/** 头像放大预览浮层：在页头、对话发言头像等非导航位置点击后放大细看，支持双指捏合、双击与滚轮缩放（ZoomStage）；
 *  打开时移入焦点并启用焦点陷阱、关闭时归还焦点，Esc 监听避让更高层模态弹层（如 ⌘K 快速切换）；
 *  专项页头打开时附带“更换头像”入口，一点直接切入 ProjectAvatarPicker。 */
import React, { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Repeat2, X, ZoomIn, ZoomOut } from 'lucide-react';
import { PROJECT_AVATARS, type ProjectAvatarName } from '@shared/api.interface';
import { Dialog, DialogFullscreenContent } from '@/components/ui/dialog';
import { RouteCloseGuard } from '@/components/ui/portal';
import { isDialogCoveredByHigherModal } from './avatarPicker';
import { ZoomStage, type ZoomHandle } from './ZoomStage';
import './lightbox.css';

export const AVATAR_LABELS: Readonly<Record<string, string>> = {
  butler: '管家',
  'bot-cobalt': '几何同事 · 钴蓝',
  'bot-coral': '几何同事 · 珊瑚红',
  'bot-emerald': '几何同事 · 翡翠绿',
  'bot-amber': '几何同事 · 琥珀橙',
  'bot-violet': '几何同事 · 紫罗兰',
  'bot-saturn': '几何同事 · 星环金',
  'bot-teal': '几何同事 · 青碧',
  'bot-berry': '几何同事 · 莓果粉',
  'G-1': '经典高饱和 · 橘方',
  'G-3': '经典高饱和 · 碧圆',
  'G-7': '经典高饱和 · 柠绿',
  'G-9': '经典高饱和 · 粉圆',
  'sea-octopus': '经典海洋 · 章鱼',
  'sea-puffer': '经典海洋 · 河豚',
  'sea-sponge': '经典海洋 · 海绵',
  'meme-chill-guy': 'Chill Guy · 淡定哥',
  'meme-this-is-fine': 'This Is Fine · 一切正常',
  'meme-stonks': 'Stonks · 涨停哥',
  'meme-red-pepe': '红温悲伤蛙 · 红温了',
  'meme-malou': '打工吗喽 · 吗喽的命也是命',
  'meme-suanniao': '蒜鸟 · 蒜鸟蒜鸟',
  'meme-cheems': 'Cheems · 已老实求放过',
  'meme-cry-thumb': '含泪点赞猫 · 没事我可以',
  'meme-huh-cat': 'Huh? 懵逼猫 · 啊？啥玩意',
  'meme-panda-sweat': '魔性熊猫头 · 汗流浃背了',
  'meme-subway-phone': '地铁老人手机',
  'meme-polite-cat': '礼貌猫 · 好的收到',
  'meme-doge': '经典 Doge · 狗头保命',
  'meme-capybara': '卡皮巴拉 · 情绪稳定',
  'meme-sweat-bean': '流汗黄豆 · 你说的对',
  'meme-huaji': '经典滑稽 · 事情不简单',
  'meme-nick-q': '黑人问号 · 啥情况',
  'meme-harold': '强颜欢笑 · 微笑面对',
  'meme-smudge-cat': '餐桌嫌弃猫 · 关我啥事',
  'meme-bongo-cat': '疯狂敲键盘猫 · 疯狂输出',
  'meme-khaby': '摊手小哥 · 就这？',
  'meme-marmot': '尖叫土拨鼠 · 啊啊啊啊',
  'meme-shushu': '悲伤鼠鼠 · 鼠鼠我啊',
  'meme-wooden-fish': '电子木鱼 · 功德 +1',
  'meme-eat-melon': '前排吃瓜',
  'meme-salted-fish': '躺平咸鱼 · 直接躺平',
  'meme-table-flip': '暴躁掀桌 · 重写吧',
  'meme-deal-with-it': '像素墨镜柴 · 问题不大',
  'meme-loading-cat': '加载宕机猫 · CPU 烧了',
  'meme-zundu-cat': '尊嘟假嘟猫 · 尊嘟假嘟？',
  'meme-touch-fish': '带薪摸鱼',
  'meme-zhenxiang': '真香警告',
  'meme-banana-cat': '香蕉猫 · 呜呜呜',
  'meme-happy-cat': '开心猫 · 耶耶耶',
  'meme-pop-cat': '啵啵猫 · 啵啵啵',
  'meme-side-eye-dog': '斜眼狗 · 你细品',
  'meme-bonk-shiba': '敲头柴 · 给我老实',
  'meme-sad-hamster': '泪眼仓鼠 · 救救我',
  'meme-scream-chicken': '尖叫鸡 · 绷不住了',
  'meme-goose-knife': '叼刀大鹅 · 搞点事情',
  'meme-fire-chaos': '火海小怪 · 毁灭吧',
  'meme-cool-frog': '拿捏青蛙 · 拿捏了',
  'meme-coffee-iv': '咖啡续命 · 冰美式',
  'meme-ddl-rush': '赶工冲刺 · 马上就好',
  'meme-code-works': '能跑别动 · 创可贴终端',
  'meme-cyber-incense': '赛博烧香 · 求一次过',
  'meme-clock-out': '准点下班 · 六点闪人',
  'meme-meeting-daze': '开会放空 · 嗯嗯对对',
  'meme-payday': '发薪狂喜 · 发工资了',
  'meme-night-owl': '熬夜战神 · 通宵战神',
  'meme-pass-pot': '甩锅大师 · 不是我的锅',
  'meme-move-bricks': '快乐搬砖 · 继续搬砖',
  'meme-galaxy-brain': '宇宙大脑 · 突然悟了',
  'meme-milk-tea': '奶茶续命 · 先喝一杯',
  'meme-panda-point': '指指点点 · 看你表现',
  'meme-smart-fox': '机智点脑 · 这波稳了',
  'meme-hold-on': '紧急叫停 · 等等不对',
  'meme-red-flower': '小红花 · 奖励红花',
  'meme-clown': '小丑竟是我',
  'meme-empty-wallet': '钱包空空 · 钱包空了',
  'meme-shock-cat': '瞳孔地震 · 离大谱',
  'meme-zen-cat': '佛系摆烂 · 一切随缘',
  'meme-lucky-koi': '暴富锦鲤 · 接好运',
  'meme-charge-duck': '冲鸭火箭 · 冲鸭！',
};

export const avatarLabel = (name: string | undefined): string => (name ? AVATAR_LABELS[name] ?? name : '');

export interface AvatarGroup {
  key: 'bot' | 'classic' | 'meme';
  title: string;
  items: readonly ProjectAvatarName[];
}

export const AVATAR_GROUPS: readonly AvatarGroup[] = [
  { key: 'bot', title: '几何同事', items: PROJECT_AVATARS.filter((n: ProjectAvatarName) => n.startsWith('bot-')) },
  { key: 'classic', title: '经典高饱和', items: PROJECT_AVATARS.filter((n: ProjectAvatarName) => n.startsWith('G-') || n.startsWith('sea-')) },
  { key: 'meme', title: '流行热梗', items: PROJECT_AVATARS.filter((n: ProjectAvatarName) => n.startsWith('meme-')) },
];

export interface AvatarZoomRequest {
  name: string;
  src: string;
  label?: string;
  onChangeAvatar?: () => void;
}

let state: AvatarZoomRequest | null = null;
const listeners = new Set<() => void>();
const emit = (): void => listeners.forEach((l: () => void) => l());
const subscribe = (cb: () => void): (() => void) => {
  listeners.add(cb);
  return () => listeners.delete(cb);
};

export function openAvatarZoom(req: AvatarZoomRequest): void {
  if (!req.src) return;
  state = req;
  emit();
}

export function closeAvatarZoom(): void {
  if (!state) return;
  state = null;
  emit();
}

export const AvatarLightbox: React.FC = () => {
  const cur: AvatarZoomRequest | null = useSyncExternalStore(subscribe, () => state);
  const dialogRef = useRef<HTMLDivElement>(null);
  const zoom = useRef<ZoomHandle>(null);
  const [big, setBig] = useState<boolean>(false);

  useEffect(() => {
    setBig(false);
  }, [cur?.name, cur?.src]);

  useEffect(() => {
    if (!cur) return undefined;
    const key = (e: KeyboardEvent): void => {
      if (e.defaultPrevented) return;
      const root: HTMLDivElement | null = dialogRef.current;
      if (!root || isDialogCoveredByHigherModal(root)) return;
      if ((e.key === '+' || e.key === '=') && !e.ctrlKey && !e.metaKey) {
        zoom.current?.zoomBy(1.5);
      } else if (e.key === '-' && !e.ctrlKey && !e.metaKey) {
        zoom.current?.zoomBy(1 / 1.5);
      } else if (e.key === '0' && !e.ctrlKey && !e.metaKey) {
        zoom.current?.reset();
      }
    };
    window.addEventListener('keydown', key);
    return () => window.removeEventListener('keydown', key);
  }, [cur]);

  const handleFinalFocus = useCallback((): boolean => {
    if (typeof document === 'undefined') return false;
    const active: Element | null = document.activeElement;
    const dialogEl: HTMLDivElement | null = dialogRef.current;
    return !active || active === document.body || Boolean(dialogEl && dialogEl.contains(active));
  }, []);

  const friendly: string = cur ? avatarLabel(cur.name) : '';
  const title: string = cur
    ? (cur.label ? `${cur.label}${friendly && friendly !== cur.label ? ` · ${friendly}` : ''}` : friendly || '头像预览')
    : '头像预览';

  return (
    <>
      <RouteCloseGuard open={Boolean(cur)} onClose={closeAvatarZoom} />
      <Dialog
        open={Boolean(cur)}
        onOpenChange={(next, details) => {
          if (next) return;
          if (details.reason === 'escape-key' && isDialogCoveredByHigherModal(dialogRef.current)) {
            details.cancel();
            return;
          }
          closeAvatarZoom();
        }}
      >
        {cur ? (
          <DialogFullscreenContent
            ref={dialogRef}
            title={title}
            zLayer="viewer"
            className="lbx lbx-av"
            aria-label="放大查看头像"
            data-testid="avatar-lightbox"
            initialFocus={dialogRef}
            finalFocus={handleFinalFocus}
            onClick={() => {
              if (!big) closeAvatarZoom();
            }}
          >
            <div className="lbx-top" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
              <span className="lbx-note">{title}</span>
              <button
                type="button"
                className="lbx-btn"
                onClick={() => zoom.current?.toggle()}
                title={big ? '回原样（双击图片也行）' : '放大（双指捏合、双击图片也行）'}
                aria-label={big ? '回原样' : '放大'}
              >
                {big ? <ZoomOut /> : <ZoomIn />}
              </button>
              <button type="button" className="lbx-btn" onClick={closeAvatarZoom} title="关闭（Esc）" aria-label="关闭">
                <X />
              </button>
            </div>
            <ZoomStage
              ref={zoom}
              src={cur.src}
              alt={title}
              resetKey={`${cur.name}-${cur.src}`}
              onBackdrop={closeAvatarZoom}
              onZoomed={setBig}
            />
            <div className="lbx-av-bar" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
              {friendly ? <span className="lbx-av-sub">{friendly}</span> : null}
              {cur.onChangeAvatar ? (
                <button
                  type="button"
                  className="lbx-av-act"
                  data-testid="avatar-lightbox-change"
                  onClick={() => {
                    const fn = cur.onChangeAvatar;
                    closeAvatarZoom();
                    fn?.();
                  }}
                >
                  <Repeat2 aria-hidden="true" />
                  <span>更换头像</span>
                </button>
              ) : null}
            </div>
          </DialogFullscreenContent>
        ) : null}
      </Dialog>
    </>
  );
};
