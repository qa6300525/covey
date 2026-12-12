/** 「放行边界」说明气泡（Base UI Popover）：电脑端挂在「托管与等待」页头右侧，手机端挂在顶栏右侧 44px 图标钮上。 */
import React from 'react';
import { Info } from 'lucide-react';
import { Button, IconButton } from '@/components/ui/button';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';

export const AutonomyBoundaryPopover: React.FC<{ compact?: boolean }> = ({ compact = false }) => (
  <Popover>
    <PopoverTrigger
      render={
        compact ? (
          <IconButton
            type="button"
            variant="quiet"
            size="md"
            label="放行边界"
            className="aut-m-info-btn"
            data-testid="autonomy-boundary-trigger"
          >
            <Info aria-hidden="true" />
          </IconButton>
        ) : (
          <Button
            type="button"
            variant="quiet"
            size="sm"
            className="aut-info-btn"
            data-testid="autonomy-boundary-trigger"
          >
            <Info aria-hidden="true" />
            <span>放行边界</span>
          </Button>
        )
      }
    />
    <PopoverContent
      side="bottom"
      align="end"
      sideOffset={8}
      title="哪些题会自动按推荐项继续"
      className="aut-boundary-pop"
      data-testid="autonomy-boundary-popover"
    >
      <div className="aut-pop-grp">
        <div className="aut-pop-row">
          <i className="aut-pop-dot is-ok" aria-hidden="true" />
          <span>
            <b>仅放行低风险常规单选题</b>：题面标明允许、单选且带唯一推荐项，超时无人回复后按推荐推进。
          </span>
        </div>
      </div>
      <div className="aut-pop-grp">
        <div className="aut-pop-row">
          <i className="aut-pop-dot is-stop" aria-hidden="true" />
          <span>
            <b>五类高危一律拦人</b>：部署上线、删除或不可逆修改、花钱、对外发送、长时间占机器，永远等你确认。
          </span>
        </div>
        <div className="aut-pop-row">
          <i className="aut-pop-dot is-stop" aria-hidden="true" />
          <span>
            <b>点名问你与多选题一律拦人</b>：你明说自己定的题、多选题、卡住求助题不会自动推进。
          </span>
        </div>
      </div>
      <div className="aut-pop-foot">
        自动推进不算你本人同意或授权，也不会写入长期记忆或决定；事后随时可停下来或改选。
      </div>
    </PopoverContent>
  </Popover>
);
