import type { ColumnsType } from "antd/es/table";
import type { CronJobSpecOutput as CronJob } from "../../../../api/types";
import { ScheduleSummary } from "./ScheduleSummary";
import {
  Commands,
  Identity,
  StateControl,
  type ColumnHandlers,
} from "./columns";
import styles from "../index.module.less";

export const createColumns = (h: ColumnHandlers): ColumnsType<CronJob> => [
  {
    title: h.t("cronJobs.name"),
    key: "name",
    width: "35%",
    render: (_, job) => <Identity job={job} h={h} />,
  },
  {
    title: h.t("cronJobs.editor.plan"),
    key: "cron",
    render: (_, job) => <ScheduleSummary job={job} />,
  },
  {
    title: h.t("common.enable"),
    key: "enabled",
    width: 144,
    align: "center",
    render: (_, job) => (
      <div className={styles.stateCell}>
        <StateControl job={job} h={h} />
      </div>
    ),
  },
  {
    title: h.t("cronJobs.action"),
    key: "action",
    width: 168,
    align: "right",
    render: (_, job) => <Commands job={job} h={h} />,
  },
];
