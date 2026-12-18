import React, { useCallback, useEffect, useState } from 'react';
import { Segmented } from 'antd';
import { useTranslation } from 'react-i18next';
import { BellOutlined } from '@ant-design/icons';
import ChartIcon from './ChartIcon';
import ChartSettingModal from './ChartSettingModal';
import ChartTimezoneModal from './ChartTimezoneModal';
import ChartScreenshotModal from './ChartScreenshotModal';
import TokenDisplay from '../TokenDisplay';
import IndicatorSelectorModal from '../IndicatorSelectorModal';
import IndicatorAlertsModal from '../IndicatorAlertsModal';
import type { Indicator, ActiveIndicator } from '../../hooks/useIndicators';
import type { OrderbookPrefs } from '../../services/chartPreferences';
import { QcTooltip } from '@/components/ui/QcTooltip';

/** 常驻图例 chip 数据：label 与图内指标 title 同构（MA20 / EMA6 / UP...），color 为图内实际线色 */
export interface IndicatorLegendChip {
  label: string;
  color: string;
}

export interface ChartPeriodItem {
  label: string;
  value: string;
}

interface ChartPeriodBarProps {
  /** 绘图栏是否展开（false 时菜单图标旋转 180°） */
  spread: boolean;
  /** 不传则隐藏收起按钮，左侧绘图栏常驻（回放页使用） */
  onToggleSpread?: () => void;
  symbol: { code: string; name?: string; base?: string };
  periods: ChartPeriodItem[];
  currentPeriod: string;
  onChangePeriod: (value: string) => void;
  activeIndicators: ActiveIndicator[];
  onToggleIndicator: (indicator: Indicator, params?: Record<string, unknown>) => void;
  /** 常驻图例 chips（overlay 均线指标，demo card-head 的 MA 图例对应物）；缺省不渲染整个图例区 */
  indicatorLegend?: IndicatorLegendChip[];
  /** QuantCell 特有的实时行情开关，由 ChartPage 传入，放在工具栏最右 */
  realtimeSlot?: React.ReactNode;
  onOpenSymbolSearch: () => void;
  currentTimezone: string;
  onTimezoneSelect: (timezone: string) => void;
  getSettings: () => Record<string, unknown>;
  onSettingChange: (path: string, value: unknown) => void;
  onRestoreDefaultSettings: () => void;
  /** 截图：由 ChartPage 调用 getConvertPictureUrl 生成 dataURL */
  getScreenshotUrl: () => string;
  /** 全屏目标元素（含工具栏与图表的主体容器） */
  fullscreenTarget: React.RefObject<HTMLElement | null>;
  /** 指标范围：all = 内置 + 自定义；builtin-local = 只展示内置指标（行情回放页） */
  indicatorScope?: 'all' | 'builtin-local';
  /**
   * 是否显示「信号提醒」入口。回放页传 false：提醒规则只对实时行情触发，
   * 在历史回放里建规则既不会响也容易误解（回放页同时开放自定义指标，
   * 不能再用 indicatorScope 兼作开关，故单列一个 prop）
   */
  showAlerts?: boolean;
  /** 订单簿偏好：null/undefined = 调用方未接订单簿（回放页），设置弹窗隐藏整个分组 */
  orderbook?: OrderbookPrefs | null;
  onOrderbookChange?: (patch: Partial<OrderbookPrefs>) => void;
  /** 设置弹窗回测成交标记备选项 */
  backtestOptions?: { label: string; value: string }[];
}

/**
 * 图表上方工具栏：复刻 klinecharts-pro 的 period-bar
 * 折叠菜单 + 品种 + 周期 + 指标/时区/设置/截图/全屏，最右接 QuantCell 的实时开关。
 * 本组件不直接持有图表实例，全部通过回调交给 ChartPage 执行。
 */
const ChartPeriodBar: React.FC<ChartPeriodBarProps> = ({
  spread,
  onToggleSpread,
  symbol,
  periods,
  currentPeriod,
  onChangePeriod,
  activeIndicators,
  onToggleIndicator,
  indicatorLegend,
  realtimeSlot,
  onOpenSymbolSearch,
  currentTimezone,
  onTimezoneSelect,
  getSettings,
  onSettingChange,
  onRestoreDefaultSettings,
  getScreenshotUrl,
  fullscreenTarget,
  indicatorScope = 'all',
  showAlerts = true,
  orderbook,
  onOrderbookChange,
  backtestOptions,
}) => {
  const { t } = useTranslation();

  const [indicatorVisible, setIndicatorVisible] = useState(false);
  const [alertsVisible, setAlertsVisible] = useState(false);
  const [settingVisible, setSettingVisible] = useState(false);
  const [timezoneVisible, setTimezoneVisible] = useState(false);
  const [screenshotVisible, setScreenshotVisible] = useState(false);
  const [screenshotUrl, setScreenshotUrl] = useState('');
  const [isFullscreen, setIsFullscreen] = useState(false);

  useEffect(() => {
    const handleFullscreenChange = () => setIsFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener('fullscreenchange', handleFullscreenChange);
    return () => document.removeEventListener('fullscreenchange', handleFullscreenChange);
  }, []);

  const toggleFullscreen = useCallback(() => {
    if (document.fullscreenElement) {
      void document.exitFullscreen();
    } else {
      void fullscreenTarget.current?.requestFullscreen();
    }
  }, [fullscreenTarget]);

  // 截图 URL 在打开弹窗时即时生成，避免图表变动后预览过期
  const handleScreenshotClick = useCallback(() => {
    setScreenshotUrl(getScreenshotUrl());
    setScreenshotVisible(true);
  }, [getScreenshotUrl]);

  return (
    <>
      <div className="chart-period-bar">
        {onToggleSpread && (
          <div className="menu-container" onClick={onToggleSpread}>
            <ChartIcon name="menu" className={`menu-icon${spread ? '' : ' rotate'}`} />
          </div>
        )}

        <div className="symbol" onClick={onOpenSymbolSearch}>
          <TokenDisplay symbol={symbol.base || 'BTC'} size={20} style={{ marginRight: 6 }} />
          <span>{symbol.name || symbol.code}</span>
        </div>

        {/* 周期条独立成滑动容器：窄屏时 overflow-x 横滑，避免整条工具栏溢出屏幕。
            内钮换 antd Segmented（design-spec §6.9 全站收口，样式由 global.css 既有段落提供） */}
        <div className="period-strip">
          <Segmented
            size="small"
            value={currentPeriod}
            onChange={(value) => onChangePeriod(value as string)}
            options={periods.map((period) => ({ label: period.label, value: period.value }))}
          />
        </div>

        <QcTooltip title={t('chart.toolbar.indicator')}><div className="item tools first" onClick={() => setIndicatorVisible(true)}>
          <ChartIcon name="indicator" className="tool-ico" />
          <span className="tool-label">{t('chart.toolbar.indicator')}</span>
        </div></QcTooltip>
        {/* 信号提醒直达入口：规则管理原本藏在编辑器提醒 Tab 三层深处；回放页一律隐藏（提醒只对实时行情触发） */}
        {showAlerts && (
          <QcTooltip title={t('chart.toolbar.alerts')}><div className="item tools" onClick={() => setAlertsVisible(true)}>
            {/* 不用 .tool-ico（CSS mask 方案），antd 字体图标直接继承文字色即可与图表图标对齐 */}
            <BellOutlined style={{ fontSize: 16, marginRight: 4 }} />
            <span className="tool-label">{t('chart.toolbar.alerts')}</span>
          </div></QcTooltip>
        )}
        <QcTooltip title={t('chart.toolbar.timezone')}><div className="item tools" onClick={() => setTimezoneVisible(true)}>
          <ChartIcon name="timezone" className="tool-ico" />
          <span className="tool-label">{t('chart.toolbar.timezone')}</span>
        </div></QcTooltip>
        <QcTooltip title={t('chart.toolbar.setting')}><div className="item tools" onClick={() => setSettingVisible(true)}>
          <ChartIcon name="setting" className="tool-ico" />
          <span className="tool-label">{t('chart.toolbar.setting')}</span>
        </div></QcTooltip>
        <QcTooltip title={t('chart.toolbar.screenshot')}><div className="item tools" onClick={handleScreenshotClick}>
          <ChartIcon name="screenshot" className="tool-ico" />
          <span className="tool-label">{t('chart.toolbar.screenshot')}</span>
        </div></QcTooltip>
        <QcTooltip
          title={isFullscreen ? t('chart.toolbar.exitFullscreen') : t('chart.toolbar.fullscreen')}
        >
          <div className="item tools" onClick={toggleFullscreen}>
            <ChartIcon name={isFullscreen ? 'exit-full-screen' : 'full-screen'} className="tool-ico" />
            <span className="tool-label">
              {isFullscreen ? t('chart.toolbar.exitFullscreen') : t('chart.toolbar.fullscreen')}
            </span>
          </div>
        </QcTooltip>

        {/* 常驻图例（demo head-right 的 s-chip 形制）：线色与图内实际线一致；hover 原有 pane
            管理条不受影响。样式见 chart-toolbars.css 的 .chart-ind-legend */}
        {indicatorLegend && indicatorLegend.length > 0 && (
          <QcTooltip title={t('chart.ohlc.legend', '主图叠加均线图例')}><div className="chart-ind-legend">
            {indicatorLegend.map((chip, i) => (
              <span key={`${chip.label}-${i}`} className="chart-ind-legend-chip">
                <i style={{ background: chip.color }} />
                {chip.label}
              </span>
            ))}
          </div></QcTooltip>
        )}

        {realtimeSlot ? <div className="live-area">{realtimeSlot}</div> : null}
      </div>

      <IndicatorSelectorModal
        visible={indicatorVisible}
        onClose={() => setIndicatorVisible(false)}
        activeIndicators={activeIndicators}
        onToggleIndicator={onToggleIndicator}
        scope={indicatorScope}
      />
      <IndicatorAlertsModal
        visible={alertsVisible}
        onClose={() => setAlertsVisible(false)}
        // 新建提醒规则的表单默认值对齐图表当前交易对与周期
        defaultSymbol={symbol.code}
        defaultPeriod={currentPeriod}
      />
      <ChartSettingModal
        open={settingVisible}
        onClose={() => setSettingVisible(false)}
        getSettings={getSettings}
        onChange={onSettingChange}
        onRestoreDefault={onRestoreDefaultSettings}
        orderbook={orderbook}
        onOrderbookChange={onOrderbookChange}
        backtestOptions={backtestOptions}
      />
      <ChartTimezoneModal
        open={timezoneVisible}
        onClose={() => setTimezoneVisible(false)}
        current={currentTimezone}
        onSelect={onTimezoneSelect}
      />
      <ChartScreenshotModal
        open={screenshotVisible}
        onClose={() => setScreenshotVisible(false)}
        url={screenshotUrl}
      />
    </>
  );
};

export default ChartPeriodBar;
