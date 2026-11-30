import { Alert, Button, Modal, Progress, Space, Tag, Typography } from "antd";
import { Check, FileText, RotateCcw, UploadCloud, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import prettyBytes from "pretty-bytes";
import { ApiRequestError } from "../../api/request";
import styles from "./KnowledgeBatchUpload.module.less";

type UploadState = "queued" | "uploading" | "succeeded" | "failed" | "blocked";
interface UploadItem {
  key: string;
  file: File;
  state: UploadState;
  error?: string;
}
interface Props {
  open: boolean;
  title?: string;
  description?: string;
  upload: (file: File) => Promise<unknown>;
  onUploaded: () => void;
  onClose: () => void;
  maxBytes?: number;
}

const IMAGE =
  /\.(?:png|apng|jpe?g|jfif|jxl|gif|webp|avif|bmp|tiff?|svg|heic|heif|ico)$/i;
const ACCEPT =
  ".md,.markdown,.mdx,.txt,.pdf,.docx,.docm,.dotx,.pptx,.pptm,.ppsx,.xlsx,.xlsm,.xltx,.odt,.odp,.ods,.rtf,.csv,.tsv,.json,.jsonl,.yaml,.yml,.toml,.xml,.html,.htm,.log,.rst,.ini,.cfg,.conf,.adoc,.sql,.doc,.ppt,.xls";

export function knowledgeUploadProblem(
  file: File,
  maxBytes?: number,
): string | undefined {
  if (file.type.toLowerCase().startsWith("image/") || IMAGE.test(file.name))
    return "图片仅保留在对话中，不保存到知识库。";
  if (maxBytes && file.size > maxBytes)
    return `文件超过 ${prettyBytes(maxBytes)} 的上传限制。`;
  return undefined;
}

export default function KnowledgeBatchUpload({
  open,
  title = "上传知识文件",
  description,
  upload,
  onUploaded,
  onClose,
  maxBytes,
}: Props) {
  const [items, setItems] = useState<UploadItem[]>([]);
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const alive = useRef(true);
  const running = useRef(false);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const add = (files: FileList | File[]) => {
    if (running.current) return;
    setItems((current) => {
      const keys = new Set(current.map((item) => item.key));
      const next = Array.from(files).flatMap((file) => {
        const key = JSON.stringify([file.name, file.size, file.lastModified]);
        if (keys.has(key)) return [];
        keys.add(key);
        const error = knowledgeUploadProblem(file, maxBytes);
        return [
          {
            key,
            file,
            state: error ? ("blocked" as const) : ("queued" as const),
            error,
          },
        ];
      });
      return [...current, ...next];
    });
  };
  const run = async (retry = false) => {
    if (running.current) return;
    const pending = items.filter(
      (item) => item.state === (retry ? "failed" : "queued"),
    );
    if (!pending.length) return;
    running.current = true;
    setBusy(true);
    let changed = false;
    for (const item of pending) {
      if (!alive.current) break;
      setItems((current) =>
        current.map((entry) =>
          entry.key === item.key
            ? { ...entry, state: "uploading", error: undefined }
            : entry,
        ),
      );
      try {
        await upload(item.file);
        changed = true;
        if (alive.current)
          setItems((current) =>
            current.map((entry) =>
              entry.key === item.key ? { ...entry, state: "succeeded" } : entry,
            ),
          );
      } catch (failure) {
        const status =
          failure instanceof ApiRequestError ? failure.status : undefined;
        const message =
          failure instanceof ApiRequestError
            ? failure.rawMessage
            : failure instanceof Error
            ? failure.message
            : "";
        const error =
          status === 403 || /403|forbidden|permission/i.test(message)
            ? "没有上传权限，请联系知识库负责人。"
            : status === 413 || /413|too_large|too large/i.test(message)
            ? "文件超过平台上传限制，请减小文件后重试。"
            : status === 409 || /exists|conflict/i.test(message)
            ? "同名文件已存在，请改名后上传，或从原资料上传新版本。"
            : "上传失败，请检查网络或文件后重试。";
        if (alive.current)
          setItems((current) =>
            current.map((entry) =>
              entry.key === item.key
                ? { ...entry, state: "failed", error }
                : entry,
            ),
          );
      }
    }
    running.current = false;
    if (alive.current) {
      setBusy(false);
      if (changed) onUploaded();
    }
  };
  const successful = items.filter((item) => item.state === "succeeded").length;
  const failed = items.filter((item) => item.state === "failed").length;
  const queued = items.filter((item) => item.state === "queued").length;
  const finished = items.filter((item) =>
    ["succeeded", "failed", "blocked"].includes(item.state),
  ).length;
  return (
    <Modal
      open={open}
      title={title}
      width={660}
      rootClassName={styles.batchModal}
      onCancel={() => !busy && onClose()}
      closable={!busy}
      maskClosable={!busy}
      keyboard={!busy}
      footer={
        <Space wrap>
          <Button onClick={onClose} disabled={busy}>
            {successful ? "完成" : "关闭"}
          </Button>
          {failed > 0 && (
            <Button
              icon={<RotateCcw size={15} />}
              onClick={() => void run(true)}
              disabled={busy}
            >
              重试失败项（{failed}）
            </Button>
          )}
          <Button
            type="primary"
            loading={busy}
            disabled={queued === 0 || busy}
            onClick={() => void run()}
          >
            {busy ? "正在上传" : `开始上传${queued ? `（${queued}）` : ""}`}
          </Button>
        </Space>
      }
    >
      {description && <p className={styles.description}>{description}</p>}
      <input
        ref={picker}
        hidden
        type="file"
        multiple
        accept={ACCEPT}
        aria-label="选择多个知识文件"
        onChange={(event) => {
          if (event.target.files) add(event.target.files);
          event.currentTarget.value = "";
        }}
      />
      <button
        type="button"
        className={`${styles.dropzone} ${dragging ? styles.dragging : ""}`}
        disabled={busy}
        onClick={() => picker.current?.click()}
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          add(event.dataTransfer.files);
        }}
      >
        <UploadCloud size={30} aria-hidden />
        <strong>拖拽文件到这里，或点击选择</strong>
        <span>支持批量选择文档、表格、演示和文本文件；图片不会入库</span>
      </button>
      {!!items.length && (
        <>
          <div className={styles.summary} role="status" aria-live="polite">
            <span>
              共 {items.length} 个文件 · 成功 {successful} 个
              {failed ? ` · 失败 ${failed} 个` : ""}
            </span>
            {!busy && (
              <Button
                size="small"
                type="text"
                onClick={() =>
                  setItems((current) =>
                    current.filter((item) => item.state === "succeeded"),
                  )
                }
              >
                清除未上传项
              </Button>
            )}
          </div>
          <Progress
            percent={Math.round((finished / items.length) * 100)}
            status={busy ? "active" : failed > 0 ? "exception" : undefined}
            showInfo={false}
          />
          <ul className={styles.queue} aria-label="上传文件队列">
            {items.map((item) => (
              <li key={item.key}>
                <FileText size={18} aria-hidden />
                <div className={styles.file}>
                  <strong title={item.file.name}>{item.file.name}</strong>
                  <Typography.Text type={item.error ? "danger" : "secondary"}>
                    {item.error || prettyBytes(item.file.size)}
                  </Typography.Text>
                </div>
                <Tag
                  icon={
                    item.state === "succeeded" ? <Check size={12} /> : undefined
                  }
                  color={
                    item.state === "succeeded"
                      ? "green"
                      : item.state === "failed"
                      ? "red"
                      : "default"
                  }
                >
                  {
                    {
                      queued: "待上传",
                      uploading: "上传中",
                      succeeded: "已上传",
                      failed: "失败",
                      blocked: "未入库",
                    }[item.state]
                  }
                </Tag>
                {!busy && item.state !== "succeeded" && (
                  <Button
                    type="text"
                    aria-label={`移除 ${item.file.name}`}
                    icon={<X size={15} />}
                    onClick={() =>
                      setItems((current) =>
                        current.filter((entry) => entry.key !== item.key),
                      )
                    }
                  />
                )}
              </li>
            ))}
          </ul>
        </>
      )}
      {failed > 0 && !busy && (
        <Alert
          showIcon
          type="warning"
          message="部分文件未上传；重试只处理失败项，不会重复上传已成功的文件。"
        />
      )}
    </Modal>
  );
}
