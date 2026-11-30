import { Avatar, Button, Select, Tag } from "antd";
import { CloseOutlined, UserOutlined } from "@ant-design/icons";
import { useId } from "react";
import { userDisplayName, userIdentityLabel } from "../../utils/userDisplay";
import styles from "./SharePeople.module.less";
import { SharingSurface } from "./SharingSurface";

export interface SharePerson {
  id: string;
  username: string;
  display_name?: string | null;
}

export function PersonIdentity({
  person,
}: {
  person: Omit<SharePerson, "id">;
}) {
  const name = userDisplayName(person);
  return (
    <SharingSurface className={styles.identity}>
      <Avatar
        size={28}
        icon={!name ? <UserOutlined /> : undefined}
        className={styles.avatar}
      >
        {name.slice(0, 1)}
      </Avatar>
      <span className={styles.identityText}>
        <strong>{name}</strong>
        {person.display_name?.trim() &&
          person.display_name.trim() !== person.username && (
            <small>{person.username}</small>
          )}
      </span>
    </SharingSurface>
  );
}

interface Props {
  people: SharePerson[];
  selectedIds: string[];
  onChange: (ids: string[]) => void;
  disabled?: boolean;
  label?: string;
}

export default function PeopleMultiSelect({
  people,
  selectedIds,
  onChange,
  disabled = false,
  label = "选择分享对象",
}: Props) {
  const inputId = useId();
  const byId = new Map(people.map((person) => [person.id, person]));
  return (
    <SharingSurface className={styles.pickerGroup}>
      <div className={styles.pickerHeader}>
        <label htmlFor={inputId}>{label}</label>
        <span className={styles.selectionCount} aria-live="polite">
          已选择 {selectedIds.length} 人
        </span>
      </div>
      <Select
        id={inputId}
        mode="multiple"
        className={styles.picker}
        aria-label={label}
        showSearch
        allowClear
        disabled={disabled}
        value={selectedIds}
        placeholder="搜索昵称或用户名，可选择多人"
        onChange={onChange}
        optionFilterProp="searchText"
        options={people.map((person) => ({
          value: person.id,
          label: userIdentityLabel(person),
          searchText: `${person.username} ${person.display_name ?? ""}`,
          person,
        }))}
        optionRender={(option) => (
          <PersonIdentity person={option.data.person} />
        )}
        tagRender={({ value, closable, onClose }) => {
          const person = byId.get(String(value));
          return (
            <Tag
              className={styles.personChip}
              title={person ? userIdentityLabel(person) : label}
              onMouseDown={(event) => {
                event.preventDefault();
                event.stopPropagation();
              }}
            >
              <Avatar size={20} className={styles.avatar}>
                {person ? userDisplayName(person).slice(0, 1) : "用"}
              </Avatar>
              <span>{person ? userDisplayName(person) : "已选择用户"}</span>
              {closable && !disabled && (
                <button
                  type="button"
                  className={styles.removeChip}
                  aria-label={`移除${
                    person ? userDisplayName(person) : "已选择用户"
                  }`}
                  onClick={(event) => {
                    event.stopPropagation();
                    onClose(event);
                  }}
                >
                  <CloseOutlined aria-hidden />
                </button>
              )}
            </Tag>
          );
        }}
        notFoundContent="没有符合条件的用户"
      />
      <div className={styles.pickerActions}>
        <Button
          type="link"
          disabled={disabled || people.length === 0}
          onClick={() => onChange(people.map((person) => person.id))}
        >
          所有可分享用户（{people.length} 人）
        </Button>
        <Button
          type="text"
          disabled={disabled || selectedIds.length === 0}
          onClick={() => onChange([])}
        >
          清空选择
        </Button>
      </div>
      <p className={styles.helper}>
        “所有人”仅选择当前符合条件的用户，不自动授权未来加入的用户。
      </p>
    </SharingSurface>
  );
}
