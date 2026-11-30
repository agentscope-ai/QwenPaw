import { Select, Spin } from "antd";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  knowledgeSharingApi,
  type KnowledgeUserCandidate,
} from "../../api/modules/knowledge";
import styles from "./index.module.less";

export interface KnowledgeUserChoice {
  user_id: string;
  label: string;
}

export const VALID_KNOWLEDGE_USER_ID =
  /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

export function knowledgeUserLabel(
  user: Pick<KnowledgeUserCandidate, "user_id"> &
    Partial<KnowledgeUserCandidate>,
): string {
  const name = user.display_name?.trim();
  if (!name) return user.username || user.user_id;
  return user.username && name !== user.username
    ? `${name} (${user.username})`
    : name;
}

interface Props {
  selected: KnowledgeUserChoice | null;
  disabled: boolean;
  onSelect: (user: KnowledgeUserChoice | null) => void;
  searchCandidates?: (
    query: string,
    signal: AbortSignal,
  ) => Promise<KnowledgeUserCandidate[]>;
}

interface UserOption {
  value: string;
  label: string;
}

export default function KnowledgeUserPicker({
  selected,
  disabled,
  onSelect,
  searchCandidates = knowledgeSharingApi.candidates,
}: Props) {
  const { t } = useTranslation();
  const [input, setInput] = useState("");
  const [users, setUsers] = useState<KnowledgeUserCandidate[]>([]);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const query = input.trim();

  useEffect(() => {
    setUsers([]);
    setFailed(false);
    const shouldSearch = query.length >= 2 && !disabled;
    setLoading(shouldSearch);
    if (!shouldSearch) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void searchCandidates(query, controller.signal)
        .then((result) => {
          if (!controller.signal.aborted) setUsers(result);
        })
        .catch(() => {
          if (!controller.signal.aborted) setFailed(true);
        })
        .finally(() => {
          if (!controller.signal.aborted) setLoading(false);
        });
    }, 250);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [disabled, query, searchCandidates]);

  const choices = users.map((user) => ({
    value: user.user_id,
    label: knowledgeUserLabel(user),
  }));
  if (
    selected &&
    !choices.some((item) => item.value === selected.user_id) &&
    !query
  ) {
    choices.unshift({ value: selected.user_id, label: selected.label });
  }
  return (
    <Select<string | undefined, UserOption>
      className={styles.userPicker}
      aria-label={t("knowledge.selectUser")}
      placeholder={t("knowledge.searchUsers")}
      showSearch
      allowClear
      virtual={false}
      filterOption={false}
      disabled={disabled}
      loading={loading}
      value={selected?.user_id}
      searchValue={input}
      onSearch={(value) => setInput(value.slice(0, 128))}
      options={choices}
      notFoundContent={
        loading ? (
          <Spin size="small" />
        ) : (
          t(
            failed
              ? "knowledge.userSearchFailed"
              : query.length < 2
              ? "knowledge.userSearchHint"
              : "knowledge.noUsers",
          )
        )
      }
      onChange={(_, option) => {
        const choice = Array.isArray(option) ? undefined : option;
        onSelect(
          choice ? { user_id: choice.value, label: choice.label } : null,
        );
        setInput("");
      }}
    />
  );
}
