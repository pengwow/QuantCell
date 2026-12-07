import { useState } from 'react';
import { Alert, App, Button, Card, DatePicker, Flex, Form } from 'antd';
import { CloudDownloadOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { backtestApi } from '@/api';
import SymbolSelect from '@/components/SymbolSelect';
import type { FavoriteGroup } from '../dataTypes';
import { ASSET_CLASS_BY_KEY } from '../assetCatalog';

const { RangePicker } = DatePicker;

/**
 * 股票「数据采集」页签：A 股日线下载（主 checkout 的 A 股线功能）。
 *
 * 只有股票类别才显示这张卡 —— 加密采集页不该出现 A 股表单（之前它跟着
 * renderCollection 一起搬进 CollectionPane，导致 CR 下也显示）。
 * 股票 K 线采集适配器接入前，这里只保留日线下载 + 说明。
 */
export default function StockCollectionPane({ favoriteGroups }: { favoriteGroups: FavoriteGroup[] }) {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const rules = ASSET_CLASS_BY_KEY.stock.rules ?? [];
  const [form] = Form.useForm();
  const [downloading, setDownloading] = useState(false);

  const handleDownload = async () => {
    try {
      const values = await form.validateFields();
      const range: [dayjs.Dayjs, dayjs.Dayjs] = values.dateRange;
      const instrumentIds: string[] = values.instrumentIds ?? [];
      setDownloading(true);
      let added = 0;
      let fetched = 0;
      for (const instrumentId of instrumentIds) {
        const result = await backtestApi.downloadCnADaily({
          instrument_id: instrumentId,
          start_date: range[0].format('YYYY-MM-DD'),
          end_date: range[1].format('YYYY-MM-DD'),
        });
        added += result.rows_added;
        fetched += result.rows_fetched;
      }
      message.success(t('cn_a_data_download_success', { fetched, added }));
    } catch (error) {
      const detail = error instanceof Error ? error.message : t('backtest_unknown_error');
      message.error(detail);
    } finally {
      setDownloading(false);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <Card className="qc-card" title={t('cn_a_data_entry_title')}>
        <Alert type="info" showIcon style={{ marginBottom: 12 }} title={t('cn_a_data_entry_hint')} />
        <Form form={form} layout="vertical">
          <Flex gap="middle" wrap align="flex-start">
            <Form.Item
              name="instrumentIds"
              label={t('backtest_instruments')}
              style={{ minWidth: 320, marginBottom: 0 }}
              rules={[{ required: true, message: t('backtest_instruments_required') }]}
            >
              <SymbolSelect
                mode="multiple"
                source={{
                  dataPools: favoriteGroups.map((group) => ({
                    id: group.id,
                    name: group.name,
                    color: group.color,
                    symbols: group.symbolIds ?? [],
                  })),
                  directSymbols: [],
                }}
                instrumentMode={{ market: 'cn_a' }}
                placeholder={t('cn_a_instruments_placeholder')}
                style={{ minWidth: 320 }}
              />
            </Form.Item>
            <Form.Item
              name="dateRange"
              label={t('date_range')}
              initialValue={[dayjs().subtract(1, 'month'), dayjs()]}
              rules={[{ required: true, message: t('please_select_date_range') }]}
              style={{ marginBottom: 0 }}
            >
              <RangePicker />
            </Form.Item>
            <Form.Item label=" " style={{ marginBottom: 0 }}>
              <Button type="primary" icon={<CloudDownloadOutlined />} loading={downloading} onClick={handleDownload}>
                {t('cn_a_data_download')}
              </Button>
            </Form.Item>
          </Flex>
        </Form>
        <div className="qc-footnote">
          <span>{t('dm_stock_collect_footnote')}</span>
        </div>
      </Card>

      {/* 采集规则三卡（与加密采集页同形制，内容随资产类别走 descriptor） */}
      {rules.length > 0 && (
        <div className="dm-rules">
          {rules.map((rule) => (
            <div className="dm-rule" key={rule.labelKey}>
              <div className="lb">{t(rule.labelKey)}</div>
              <div className="v">{t(rule.valueKey)}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
