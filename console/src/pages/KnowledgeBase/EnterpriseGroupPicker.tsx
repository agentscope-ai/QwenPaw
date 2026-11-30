import { Alert, Button, Empty, Select, Spin } from "antd";
import { RefreshCw, UsersRound } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { KnowledgeGroup } from "../../api/modules/knowledge";
import styles from "./EnterpriseMembers.module.less";

export default function EnterpriseGroupPicker({
  groups,
  value,
  loading,
  error,
  disabled,
  onChange,
  onRetry,
}: {
  groups: KnowledgeGroup[];
  value?: string;
  loading: boolean;
  error: string;
  disabled: boolean;
  onChange: (id: string | undefined) => void;
  onRetry: () => void;
}) {
  const { t } = useTranslation();
  return (
    <div className={styles.groupPicker}>
      <Select<string | undefined>
        value={value}
        allowClear
        showSearch
        optionFilterProp="searchText"
        disabled={disabled || loading || !!error}
        loading={loading}
        aria-label={t("enterpriseManagement.selectGroups", "选择用户组")}
        placeholder={t("enterpriseManagement.searchGroups", "搜索并选择用户组")}
        onChange={onChange}
        options={groups.map((group) => ({
          value: group.id,
          searchText: group.name,
          label: (
            <span className={styles.groupOption}>
              <UsersRound size={16} />
              <span>{group.name}</span>
              {typeof group.member_count === "number" && (
                <small>
                  {t(
                    "enterpriseManagement.groupMemberCount",
                    "{{count}} 位成员",
                    { count: group.member_count },
                  )}
                </small>
              )}
            </span>
          ),
        }))}
        notFoundContent={
          loading ? (
            <Spin size="small" />
          ) : (
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description={t(
                "enterpriseManagement.noGroups",
                "暂无可选择的用户组",
              )}
            />
          )
        }
      />
      {error && (
        <Alert
          showIcon
          type="error"
          message={error}
          action={
            <Button
              size="small"
              icon={<RefreshCw size={14} />}
              onClick={onRetry}
              disabled={disabled}
            >
              {t("enterpriseManagement.retry", "重新加载")}
            </Button>
          }
        />
      )}
      {!loading && !error && !groups.length && (
        <div className={styles.fieldHint}>
          {t("enterpriseManagement.noGroups", "暂无可选择的用户组")}
        </div>
      )}
    </div>
  );
}
