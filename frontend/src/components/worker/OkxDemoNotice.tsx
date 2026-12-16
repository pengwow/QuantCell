import { Alert } from 'antd';
import { useTranslation } from 'react-i18next';

/**
 * OKX 当前只接 Demo（testnet）执行环境：选中 OKX 时显式标注，
 * 避免用户把演示盘成交误当成真实资金。
 */
export default function OkxDemoNotice({ venue }: { venue?: string }) {
  const { t } = useTranslation();
  if (venue !== 'OKX') return null;
  return <Alert type="info" showIcon message={t('worker_okx_demo_notice')} style={{ marginBottom: 12 }} />;
}
