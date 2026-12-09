import { useTranslation } from "react-i18next";
import { SharedModal } from "../../../components/interaction/SharedModal";

export default function ChatRouteNotFoundDialog({
  onNewChat,
}: {
  onNewChat: () => void;
}) {
  const { t } = useTranslation();

  return (
    <SharedModal
      open
      title={t("chat.routeNotFoundTitle")}
      okText={t("chat.newTask")}
      footer={(_, { OkBtn }) => <OkBtn />}
      closable={false}
      keyboard
      maskClosable
      onOk={onNewChat}
      onCancel={onNewChat}
    >
      {t("chat.routeNotFoundDescription")}
    </SharedModal>
  );
}
