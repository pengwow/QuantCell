/**
 * 交易详情表格组件（round-trip 开平配对契约）
 * 契约与后端 backtest_loop._build_round_trip_trades 输出一一对应，
 * 2026-07-25 起引擎只产出该格式，旧格式数据由详情页空态提示
 */
import { Table, Tag, Tooltip, theme } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import type { Trade, TradeFill } from '../types/backtest';
import { useGlobalPageSize } from '../hooks/useGlobalPageSize';

import { fmtNum } from './tradeFormat';

export type { Trade };

// 组件属性接口
export interface TradeTableProps {
  data: Trade[];
  loading?: boolean;
  pagination?: boolean;
  // 可选行类名（如组合回放中新成交行高亮）
  rowClassName?: (record: Trade) => string;
  // 可选：完整 instrument_id → 杠杆。传了才显示「保证金占用」列。
  leverageByInstrument?: Record<string, number>;
}

const formatPrice = (price: number): string => fmtNum(price, 4);

const formatQuantity = (quantity: number): string => fmtNum(quantity, 4);

const formatVolume = (volume: number): string => fmtNum(volume, 2);

const TradeTable = ({
  data,
  loading = false,
  pagination = true,
  rowClassName,
  leverageByInstrument,
}: TradeTableProps) => {
  const { token } = theme.useToken();
  // 分页大小跟随全局配置（条数切换器即全站开关），未指定 current 时页码仍由表格内部管理
  const [pageSize, setPageSize] = useGlobalPageSize();

  const leverageMap = leverageByInstrument ?? {};
  const showMarginColumn = Object.keys(leverageMap).length > 0;

  const columns: ColumnsType<Trade> = [
    {
      title: '时间',
      dataIndex: 'formatted_time',
      key: 'formatted_time',
      sorter: (a, b) => a.timestamp - b.timestamp,
    },
    {
      title: '方向',
      dataIndex: 'direction',
      key: 'direction',
      // direction 是持仓方向（long/short）；null = 未配对（Worker 分组视图）
      render: (value: string | null) => {
        if (value === null) return <Tag>未配对</Tag>;
        return value === 'long' ? <Tag color="green">多</Tag> : <Tag color="red">空</Tag>;
      },
    },
    {
      title: '开仓价',
      dataIndex: 'entry_price',
      key: 'entry_price',
      render: (value: number) => formatPrice(value),
      align: 'right',
    },
    {
      title: '平仓价',
      dataIndex: 'exit_price',
      key: 'exit_price',
      render: (value: number) => formatPrice(value),
      align: 'right',
    },
    {
      title: '数量',
      dataIndex: 'quantity',
      key: 'quantity',
      render: (value: number) => formatQuantity(value),
      align: 'right',
    },
    {
      title: '金额',
      key: 'notional',
      // 契约无金额字段，按开仓价 × quantity 计算
      render: (_: unknown, record: Trade) => formatVolume(record.entry_price * record.quantity),
      align: 'right',
    },
    // 保证金占用：只有调用方传入杠杆时出现（未启用保证金/现货回测不传）
    ...(showMarginColumn
      ? ([
          {
            title: (
              <Tooltip title="按「开仓名义价值 ÷ 杠杆」估算的初始保证金占用；全仓模式引擎不逐笔记账单笔占用，跨档位时实际费率可能不同">
                <span>保证金占用</span>
              </Tooltip>
            ),
            key: 'initial_margin',
            render: (_: unknown, record: Trade) => {
              const leverage = leverageMap[record.instrument_id];
              if (!leverage || leverage <= 0) return '-';
              return formatVolume((record.entry_price * record.quantity) / leverage);
            },
            align: 'right',
          },
        ] as ColumnsType<Trade>)
      : []),
    {
      title: '收益',
      dataIndex: 'pnl',
      key: 'pnl',
      // 已实现盈亏，正绿负红，附收益率
      render: (value: number, record: Trade) => (
        <span
          style={{
            color: value >= 0 ? 'var(--qc-success)' : 'var(--qc-error)',
            fontWeight: 500,
          }}
        >
          {fmtNum(value, 4)} ({fmtNum(record.return_pct, 2)}%)
        </span>
      ),
      align: 'right',
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      render: (value: string) => (
        <span style={{ color: token.colorTextTertiary, fontSize: 12 }}>
          {value === 'unpaired' ? '未配对' : '已平仓'}
        </span>
      ),
    },
    {
      title: '标的',
      dataIndex: 'instrument_id',
      key: 'instrument_id',
      render: (value: string) => <span style={{ fontFamily: 'monospace' }}>{value || '-'}</span>,
      ellipsis: true,
    },
  ];

  // 行内展开：逐笔成交明细（开仓 + 平仓 fill）
  const renderFills = (record: Trade) => {
    const fills = record.fills ?? [];
    const cols: ColumnsType<TradeFill> = [
      { title: '成交时间', dataIndex: 'formatted_time', key: 't' },
      {
        title: '方向',
        dataIndex: 'side',
        key: 'side',
        render: (v: string) => (
          <Tag color={v === 'buy' ? 'green' : 'red'}>{v === 'buy' ? '买入' : '卖出'}</Tag>
        ),
      },
      {
        title: '开/平',
        dataIndex: 'offset',
        key: 'off',
        render: (v: string) => <Tag>{v === 'open' ? '开仓' : '平仓'}</Tag>,
      },
      { title: '成交价', dataIndex: 'price', key: 'p', render: (v: number) => fmtNum(v, 4), align: 'right' },
      { title: '数量', dataIndex: 'quantity', key: 'q', render: (v: number) => fmtNum(v, 4), align: 'right' },
    ];
    return (
      <div style={{ padding: '8px 0' }}>
        {fills.length === 0 ? (
          <span style={{ color: 'var(--qc-text-quaternary)' }}>无逐笔明细</span>
        ) : (
          <Table size="small" rowKey="fill_id" columns={cols} dataSource={fills} pagination={false} />
        )}
      </div>
    );
  };

  return (
    <Table
      columns={columns}
      dataSource={data}
      expandable={{ expandedRowRender: renderFills }}
      // 多品种 round-trip 编号可能重复，叠加完整 instrument_id 保证唯一。
      rowKey={(record) => `${record.instrument_id}-${record.trade_id}`}
      loading={loading}
      pagination={
        pagination
          ? {
              showSizeChanger: true,
              showQuickJumper: true,
              showTotal: (total, range) =>
                `第 ${range[0]}-${range[1]} 条，共 ${total} 条`,
              pageSize,
              onChange: (_page, size) => setPageSize(size),
            }
          : false
      }
      size="small"
      scroll={{ x: 'max-content' }}
      rowClassName={rowClassName}
    />
  );
};

export default TradeTable;
