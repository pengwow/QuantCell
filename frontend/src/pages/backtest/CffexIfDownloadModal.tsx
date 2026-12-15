import { useEffect, useState } from 'react';
import { Alert, App, Button, DatePicker, Form, Modal, Progress, Space, Typography } from 'antd';
import { useTranslation } from 'react-i18next';
import type { Dayjs } from 'dayjs';
import InstrumentSelect from '@/components/InstrumentSelect';
import { downloadCffexIfDailyBatch } from './cffexIfDownload';

const { RangePicker } = DatePicker;
const { Text } = Typography;

interface DownloadFormValues {
  instrumentIds?: string[];
  range?: [Dayjs, Dayjs];
}

/** 独立下载入口；合约选择器复用含 delisted 的 IF 目录。 */
export default function CffexIfDownloadModal({
  open,
  initialInstrumentIds,
  initialRange,
  onCancel,
}: {
  open: boolean;
  initialInstrumentIds?: string[];
  initialRange?: [Dayjs, Dayjs];
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const [form] = Form.useForm<DownloadFormValues>();
  const [downloading, setDownloading] = useState(false);
  const [progress, setProgress] = useState({ completed: 0, total: 0, current: '' });
  const [failure, setFailure] = useState('');

  useEffect(() => {
    if (!open) return;
    form.setFieldsValue({
      instrumentIds: initialInstrumentIds ?? [],
      range: initialRange,
    });
    setFailure('');
    setProgress({ completed: 0, total: 0, current: '' });
  }, [open, initialInstrumentIds, initialRange, form]);

  const handleDownload = async () => {
    const values = await form.validateFields().catch(() => null);
    if (!values?.instrumentIds?.length) {
      message.warning(t('cffex_if_download_select_required'));
      return;
    }
    if (!values.range?.[0] || !values.range[1]) {
      message.warning(t('cffex_if_download_range_required'));
      return;
    }

    setDownloading(true);
    setFailure('');
    setProgress({ completed: 0, total: values.instrumentIds.length, current: '' });
    try {
      const summary = await downloadCffexIfDailyBatch({
        instrumentIds: values.instrumentIds,
        startDate: values.range[0].format('YYYY-MM-DD'),
        endDate: values.range[1].format('YYYY-MM-DD'),
        onProgress: (completed, total, current) => setProgress({ completed, total, current }),
      });
      message.success(t('cffex_if_download_done', {
        fetched: summary.rowsFetched,
        added: summary.rowsAdded,
      }));
      onCancel();
    } catch (error) {
      const detail = error instanceof Error ? error.message : String(error);
      setFailure(t('cffex_if_download_failed', { message: detail }));
    } finally {
      setDownloading(false);
    }
  };

  return (
    <Modal
      title={t('cffex_if_download_title')}
      open={open}
      onCancel={downloading ? undefined : onCancel}
      closable={!downloading}
      maskClosable={!downloading}
      footer={[
        <Button key="cancel" disabled={downloading} onClick={onCancel}>{t('cancel')}</Button>,
        <Button key="download" type="primary" loading={downloading} onClick={handleDownload}>
          {t('cffex_if_download_start')}
        </Button>,
      ]}
      width={600}
    >
      <Space orientation="vertical" size="middle" style={{ display: 'flex', width: '100%' }}>
        <Text type="secondary">{t('cffex_if_download_hint')}</Text>
        <Form form={form} layout="vertical">
          <Form.Item
            name="instrumentIds"
            label={t('backtest_instruments')}
            rules={[{ required: true, message: t('cffex_if_download_select_required') }]}
          >
            <InstrumentSelect
              mode="multiple"
              assetClass="futures"
              venue="CFFEX"
              instrumentClass="futures"
              allowPools={false}
            />
          </Form.Item>
          <Form.Item
            name="range"
            label={t('backtest_time_range')}
            rules={[{ required: true, message: t('cffex_if_download_range_required') }]}
          >
            <RangePicker format="YYYY-MM-DD" style={{ width: '100%' }} />
          </Form.Item>
        </Form>

        {progress.total > 0 && (
          <div>
            <Progress
              percent={Math.round((progress.completed / progress.total) * 100)}
              status={failure ? 'exception' : undefined}
            />
            <Text type="secondary">
              {t('cffex_if_download_progress', {
                completed: progress.completed,
                total: progress.total,
              })}
              {progress.current ? ` · ${t('cffex_if_downloading_contract', { instrumentId: progress.current })}` : ''}
            </Text>
          </div>
        )}
        {failure && <Alert type="error" showIcon title={failure} />}
      </Space>
    </Modal>
  );
}
