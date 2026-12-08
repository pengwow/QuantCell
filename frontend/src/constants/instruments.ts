/**
 * stock_instruments.board 的取值：后端枚举（CSV 导入写入），不是 UI 文案。
 *
 * labelKey 是给人看的中文名，value 是写库 / 传 `?board=` 的数据值 —— 两者分开，
 * 别把 t(labelKey) 当过滤值发出去（英文界面下会把 `主板` 变成 "Main board" 而查不到）。
 */
export const STOCK_BOARDS = [
  { value: '主板', labelKey: 'dm_board_main' },
  { value: '创业板', labelKey: 'dm_board_gem' },
  { value: '科创板', labelKey: 'dm_board_star' },
  { value: '北交所', labelKey: 'dm_board_bse' },
] as const;

export const STOCK_BOARD_LABEL_KEY: Record<string, string> = Object.fromEntries(
  STOCK_BOARDS.map(({ value, labelKey }) => [value, labelKey]),
);
