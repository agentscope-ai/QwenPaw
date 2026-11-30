import { Alert, Button, Empty, Skeleton, Space } from "antd";
import { Download } from "lucide-react";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import type { KnowledgeTextPage } from "../../api/modules/knowledge";
import { useAppMessage } from "../../hooks/useAppMessage";
import {
  DownloadCancelledError,
  downloadFileFromUrl,
} from "../../utils/downloadFileFromUrl";
import styles from "./index.module.less";

export function KnowledgeDownloadButton({
  name,
  url,
}: {
  name: string;
  url: string;
}) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [loading, setLoading] = useState(false);
  const download = async () => {
    setLoading(true);
    try {
      await downloadFileFromUrl(url, name, { preferResponseFilename: true });
    } catch (error) {
      if (
        !(error instanceof DownloadCancelledError) &&
        !(error instanceof DOMException && error.name === "AbortError")
      ) {
        message.error(t("files.personalLibrary.downloadFailed"));
      }
    } finally {
      setLoading(false);
    }
  };
  return (
    <Button
      size="small"
      icon={<Download size={14} />}
      loading={loading}
      onClick={() => void download()}
    >
      {t("files.personalLibrary.download")}
    </Button>
  );
}

interface Props {
  name: string;
  load: (offset: number, signal: AbortSignal) => Promise<KnowledgeTextPage>;
  onClose?: () => void;
  revision?: number;
}

export default function KnowledgeTextPreview({
  name,
  load,
  onClose,
  revision,
}: Props) {
  const { t } = useTranslation();
  const [offsets, setOffsets] = useState([0]);
  const [response, setResponse] = useState<{
    offset: number;
    page: KnowledgeTextPage;
  } | null>(null);
  const [failed, setFailed] = useState(false);
  const offset = offsets[offsets.length - 1];
  const text = response?.offset === offset ? response.page : null;

  useEffect(() => {
    const controller = new AbortController();
    setFailed(false);
    void load(offset, controller.signal)
      .then((page) => {
        if (!controller.signal.aborted) setResponse({ offset, page });
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setResponse(null);
          setFailed(true);
        }
      });
    return () => controller.abort();
  }, [load, offset, revision]);

  const next = text?.next_offset;
  return (
    <section className={styles.preview} aria-label={name}>
      {onClose && (
        <header className={styles.row}>
          <strong>{name}</strong>
          <Button size="small" onClick={onClose}>
            {t("common.close")}
          </Button>
        </header>
      )}
      {failed ? (
        <Alert showIcon type="error" message={t("knowledge.previewFailed")} />
      ) : !text ? (
        <Skeleton active paragraph={{ rows: 4 }} />
      ) : text.content ? (
        <pre>{text.content}</pre>
      ) : (
        <Empty description={t("knowledge.emptyText")} />
      )}
      {text?.truncated && next == null && (
        <p>{t("knowledge.partialPreview")}</p>
      )}
      {(offsets.length > 1 || next != null) && (
        <Space>
          <Button
            size="small"
            disabled={offsets.length <= 1}
            onClick={() => setOffsets((current) => current.slice(0, -1))}
          >
            {t("files.personalLibrary.previewPrevious")}
          </Button>
          <Button
            size="small"
            disabled={next == null || next <= offset}
            onClick={() => {
              if (next != null && next > offset)
                setOffsets((current) => [...current, next]);
            }}
          >
            {t("files.personalLibrary.previewNext")}
          </Button>
        </Space>
      )}
    </section>
  );
}
