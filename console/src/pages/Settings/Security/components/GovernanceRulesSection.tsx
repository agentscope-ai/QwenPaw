import InlineHelp from "@/components/InlineHelp";
import { Button, Switch } from "@agentscope-ai/design";
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import api from "../../../../api";
import type { GovernanceBuiltinRule } from "../../../../api/modules/security";
import { useAppMessage } from "../../../../hooks/useAppMessage";
import styles from "../index.module.less";

/**
 * Switches for the ASK rules built into the governance policy. Each change is
 * saved immediately, and the list always shows the state the server returned.
 */
export function GovernanceRulesSection() {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [rules, setRules] = useState<GovernanceBuiltinRule[]>([]);
  const [loadFailed, setLoadFailed] = useState(false);
  const [savingMatch, setSavingMatch] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoadFailed(false);
    try {
      setRules(await api.getGovernanceBuiltinRules());
    } catch {
      setLoadFailed(true);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const toggle = async (match: string, enabled: boolean) => {
    setSavingMatch(match);
    try {
      setRules(
        await api.updateGovernanceBuiltinRules({
          disabled_builtin_rules: rules
            .filter((rule) => (rule.match === match ? !enabled : !rule.enabled))
            .map((rule) => rule.match),
        }),
      );
    } catch {
      message.error(t("security.governanceRules.saveFailed"));
    } finally {
      setSavingMatch(null);
    }
  };

  const title = t("security.governanceRules.title");

  return (
    <div className={styles.sectionContainer}>
      <div className={styles.sectionHeader}>
        <h2 className={styles.sectionTitle}>
          {title}
          <InlineHelp subject={title}>
            {t("security.governanceRules.description")}
          </InlineHelp>
        </h2>
      </div>
      {loadFailed ? (
        <div role="alert">
          <span className={styles.stateTextError}>
            {t("security.governanceRules.loadFailed")}
          </span>{" "}
          <Button size="small" onClick={() => void load()}>
            {t("environments.retry")}
          </Button>
        </div>
      ) : (
        <div className={styles.governanceRulesList}>
          {rules.map((rule) => (
            <div key={rule.match} className={styles.shellEvasionItem}>
              <div className={styles.shellEvasionItemInfo}>
                <code className={styles.governanceRuleMatch}>{rule.match}</code>
                <span className={styles.governanceRuleReason}>
                  {rule.reason}
                </span>
              </div>
              <Switch
                aria-label={rule.match}
                size="small"
                checked={rule.enabled}
                loading={savingMatch === rule.match}
                disabled={!rule.configurable || savingMatch !== null}
                onChange={(checked) => void toggle(rule.match, checked)}
              />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
