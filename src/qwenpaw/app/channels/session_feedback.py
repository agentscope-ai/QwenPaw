# -*- coding: utf-8 -*-
"""Native messaging receipts and command feedback in the agent's language."""

from collections import Counter

from ...runtime.session_input import InputReceipt, SessionInput
from ...runtime.session_commands import queue_label

_MESSAGES = {
    "zh": {
        "queued": "#{number} {preview}已进入消息队列。",
        "preview": "【{text}】",
        "view": "查看队列",
        "send": "立即处理",
        "cancel": "取消该条",
        "empty": "你目前没有排队中的消息。",
        "list": "你的消息队列（{count} 条）",
        "stop": "停止当前任务",
        "clear": "清空队列",
        "commands": "可用命令（N 为消息编号）",
        "stop_all": "停止当前任务并清空队列",
        "steer": "已收到对当前任务的补充。",
        "cancelled": "已从队列中取消 {count} 条消息。",
        "stopping": "正在停止当前任务。",
        "stopped": "当前任务已停止。",
        "continuing": "队列中的消息将继续处理。",
        "image": "图片",
        "file": "文件",
        "video": "视频",
        "audio": "音频",
        "attachment": "附件",
        "steer_not_applied": "当前任务未能使用这条补充。请作为新消息发送。",
        "previous_stop_failed": "上个任务未能停止，这条消息尚未执行。",
        "missing_command_body": "请在 /{command} 后输入消息内容。",
        "unexpected_stop_arguments": "/stop 停止当前任务，/stop all 同时清空队列。取消单条请用 /cancel #编号。",
        "invalid_queue_command": "请用 /queue 查看编号，再用 /cancel #编号 或 /sendnow #编号。",
        "unknown_input": "队列中找不到这条消息。请用 /queue 查看最新列表。",
        "no_active_run": "当前没有正在执行的任务。",
        "stale_run": "指定的任务已经结束。",
        "run_not_accepting_steering": "当前任务无法接收补充消息。",
        "run_control_denied": "你无法在这个对话中控制该任务。",
        "stop_failed": "未能停止当前任务。",
        "run_already_stopping": "当前任务正在停止，请稍候。",
        "workspace_unavailable": "工作区暂不可用，消息未被接收。请稍后重试。",
        "capacity": "暂时无法接收消息，请稍后重试。",
        "upload_full": "未接收此附件，请先为之前的附件发送文字说明。",
        "input_too_large": "消息过大，请缩短内容或发送文件链接。",
        "inbox_full": "消息队列已满，这条消息未被接收。请用 /queue 查看，或用 /cancel #编号 取消待办。",
    },
    "en": {
        "queued": "Message #{number} {preview}is in your queue.",
        "preview": "“{text}” ",
        "view": "View queue",
        "send": "Send now",
        "cancel": "Cancel message",
        "empty": "You have no messages in the queue.",
        "list": "Messages in your queue ({count})",
        "stop": "Stop current task",
        "clear": "Clear queue",
        "commands": "Commands (N is the message number)",
        "stop_all": "Stop current task and clear your queue",
        "steer": "Received your update for the current task.",
        "cancelled": "Messages removed from your queue: {count}.",
        "stopping": "Stopping the current task.",
        "stopped": "The current task has stopped.",
        "continuing": "Queued messages will still be processed.",
        "image": "Image",
        "file": "File",
        "video": "Video",
        "audio": "Audio",
        "attachment": "Attachment",
        "steer_not_applied": "The task could not use this addition. You can send it as a new message.",
        "previous_stop_failed": "The previous task could not stop. This message was not started.",
        "missing_command_body": "Enter a message after /{command}.",
        "unexpected_stop_arguments": (
            "Use /stop for the current task, /stop all to also clear the queue, "
            "or /cancel #N for one message."
        ),
        "invalid_queue_command": "Use /queue to find the number, then /cancel #N or /sendnow #N.",
        "unknown_input": "That message is no longer waiting. Use /queue to check your queue.",
        "no_active_run": "There is no active task for this command.",
        "stale_run": "The targeted task has already ended.",
        "run_not_accepting_steering": "This task cannot accept the requested input.",
        "run_control_denied": "You cannot control this task from this conversation.",
        "stop_failed": "The task did not finish stopping.",
        "run_already_stopping": "The current task is already stopping.",
        "workspace_unavailable": "This workspace is unavailable. Please send your message again later.",
        "capacity": "Message not accepted. Please try again later.",
        "upload_full": "Attachment not accepted. Send a caption for earlier files first.",
        "input_too_large": "Message too large. Send a smaller message or a file link.",
        "inbox_full": "Your queue is full. Message not accepted. Use /queue to view it or /cancel #N to free space.",
    },
    "ja": {
        "queued": "メッセージ #{number}{preview} をキューに追加しました。",
        "preview": "「{text}」",
        "view": "一覧",
        "send": "今すぐ実行",
        "cancel": "この項目を取消",
        "empty": "待機中のメッセージはありません。",
        "list": "待機中のメッセージ（{count} 件）",
        "stop": "現在のタスクを停止",
        "clear": "待ち行列を空にする",
        "commands": "コマンド（N はメッセージ番号）",
        "stop_all": "現在のタスクを停止してキューを空にする",
        "steer": "現在のタスクへの補足を受け取りました。",
        "cancelled": "待ち行列から {count} 件を取り消しました。",
        "stopping": "現在のタスクを停止しています。",
        "stopped": "現在のタスクを停止しました。",
        "continuing": "待機中のメッセージは引き続き処理されます。",
        "image": "画像",
        "file": "ファイル",
        "video": "動画",
        "audio": "音声",
        "attachment": "添付",
        "steer_not_applied": "補足を反映できませんでした。新しいメッセージとして送信してください。",
        "previous_stop_failed": "前のタスクを停止できず、このメッセージを処理できませんでした。",
        "missing_command_body": "/{command} の後にメッセージを入力してください。",
        "unexpected_stop_arguments": "/stop で現在のタスクを停止、/stop all で待ち行列も消去。1 件の取消は /cancel #N。",
        "invalid_queue_command": "/queue で番号を確認し、/cancel #N または /sendnow #N を使ってください。",
        "unknown_input": "そのメッセージは待機中ではありません。/queue で確認してください。",
        "no_active_run": "実行中のタスクがありません。",
        "stale_run": "指定したタスクは終了しました。",
        "run_not_accepting_steering": "現在のタスクに補足を送れません。",
        "run_control_denied": "この会話からはタスクを操作できません。",
        "stop_failed": "タスクを停止できませんでした。",
        "run_already_stopping": "タスクを停止しています。お待ちください。",
        "workspace_unavailable": "ワークスペースが利用できません。後でもう一度送信してください。",
        "capacity": "受け付けられませんでした。後でもう一度お試しください。",
        "upload_full": "添付できません。先に前のファイルの説明を送ってください。",
        "input_too_large": "メッセージが大きすぎます。短くするかリンクを送ってください。",
        "inbox_full": "待ち行列が満杯です。メッセージは未受理です。/queue で確認し、/cancel #N で取り消せます。",
    },
    "ru": {
        "queued": "Сообщение №{number} {preview}добавлено в очередь.",
        "preview": "«{text}» ",
        "view": "Показать очередь",
        "send": "Выполнить сейчас",
        "cancel": "Отменить сообщение",
        "empty": "У вас нет сообщений в очереди.",
        "list": "Ваши сообщения в очереди ({count})",
        "stop": "Остановить задачу",
        "clear": "Очистить очередь",
        "commands": "Команды (N — номер сообщения)",
        "stop_all": "Остановить задачу и очистить очередь",
        "steer": "Получено дополнение к текущей задаче.",
        "cancelled": "Удалено из вашей очереди: {count}.",
        "stopping": "Останавливаю текущую задачу.",
        "stopped": "Текущая задача остановлена.",
        "continuing": "Сообщения в очереди будут обработаны.",
        "image": "Изображение",
        "file": "Файл",
        "video": "Видео",
        "audio": "Аудио",
        "attachment": "Вложение",
        "steer_not_applied": "Дополнение не применено. Отправьте его отдельным сообщением.",
        "previous_stop_failed": "Не удалось остановить предыдущую задачу. Новая не запущена.",
        "missing_command_body": "Введите текст после /{command}.",
        "unexpected_stop_arguments": (
            "/stop останавливает задачу, /stop all также очищает очередь. Для "
            "одного сообщения используйте /cancel #N."
        ),
        "invalid_queue_command": "Узнайте номер через /queue и введите /cancel #N или /sendnow #N.",
        "unknown_input": "Такого сообщения в очереди нет. Проверьте /queue.",
        "no_active_run": "Нет активной задачи.",
        "stale_run": "Указанная задача уже завершена.",
        "run_not_accepting_steering": "Эта задача не принимает дополнения.",
        "run_control_denied": "Из этого чата нельзя управлять задачей.",
        "stop_failed": "Не удалось остановить задачу.",
        "run_already_stopping": "Задача останавливается. Подождите.",
        "workspace_unavailable": "Рабочая область недоступна. Отправьте сообщение позже.",
        "capacity": "Сообщение не принято. Попробуйте позже.",
        "upload_full": "Вложение не принято. Сначала отправьте описание предыдущих файлов.",
        "input_too_large": "Сообщение слишком велико. Сократите его или отправьте ссылку.",
        "inbox_full": "Очередь заполнена. Сообщение не принято. Просмотр: /queue. Отмена: /cancel #N.",
    },
    "pt": {
        "queued": "Mensagem #{number} {preview}adicionada à fila.",
        "preview": "“{text}” ",
        "view": "Ver fila",
        "send": "Enviar agora",
        "cancel": "Cancelar mensagem",
        "empty": "Você não tem mensagens na fila.",
        "list": "Suas mensagens na fila ({count})",
        "stop": "Parar tarefa atual",
        "clear": "Limpar fila",
        "commands": "Comandos (N é o número da mensagem)",
        "stop_all": "Parar a tarefa atual e limpar a fila",
        "steer": "Recebi o complemento para a tarefa atual.",
        "cancelled": "Mensagens retiradas da fila: {count}.",
        "stopping": "Parando a tarefa atual.",
        "stopped": "A tarefa atual foi interrompida.",
        "continuing": "As mensagens da fila serão processadas.",
        "image": "Imagem",
        "file": "Arquivo",
        "video": "Vídeo",
        "audio": "Áudio",
        "attachment": "Anexo",
        "steer_not_applied": "Não foi possível aplicar este complemento. Envie uma nova mensagem.",
        "previous_stop_failed": "A tarefa anterior não parou. A nova não foi iniciada.",
        "missing_command_body": "Digite uma mensagem após /{command}.",
        "unexpected_stop_arguments": (
            "Use /stop para parar a tarefa, /stop all para limpar a fila também "
            "ou /cancel #N para cancelar uma mensagem."
        ),
        "invalid_queue_command": "Veja o número em /queue e use /cancel #N ou /sendnow #N.",
        "unknown_input": "A mensagem não está na fila. Confira com /queue.",
        "no_active_run": "Não há tarefas em execução.",
        "stale_run": "A tarefa indicada já terminou.",
        "run_not_accepting_steering": "A tarefa atual não aceita complementos.",
        "run_control_denied": "Você não pode controlar esta tarefa nesta conversa.",
        "stop_failed": "Não foi possível parar a tarefa.",
        "run_already_stopping": "A tarefa está sendo interrompida. Aguarde.",
        "workspace_unavailable": "O espaço de trabalho está indisponível. Reenvie a mensagem mais tarde.",
        "capacity": "Mensagem não aceita. Tente novamente mais tarde.",
        "upload_full": "Anexo não aceito. Envie uma legenda para os arquivos anteriores.",
        "input_too_large": "Mensagem muito grande. Reduza o tamanho ou envie um link.",
        "inbox_full": "Fila cheia. Mensagem não aceita. Consulte /queue ou cancele com /cancel #N.",
    },
    "id": {
        "queued": "Pesan #{number} {preview}masuk antrean.",
        "preview": "“{text}” ",
        "view": "Lihat antrean",
        "send": "Kirim sekarang",
        "cancel": "Batalkan pesan",
        "empty": "Tidak ada pesan dalam antrean Anda.",
        "list": "Antrean pesan Anda ({count})",
        "stop": "Hentikan tugas saat ini",
        "clear": "Kosongkan antrean",
        "commands": "Perintah (N adalah nomor pesan)",
        "stop_all": "Hentikan tugas saat ini dan kosongkan antrean",
        "steer": "Tambahan untuk tugas saat ini sudah diterima.",
        "cancelled": "Pesan yang dihapus dari antrean: {count}.",
        "stopping": "Menghentikan tugas saat ini.",
        "stopped": "Tugas saat ini telah dihentikan.",
        "continuing": "Pesan dalam antrean tetap diproses.",
        "image": "Gambar",
        "file": "Berkas",
        "video": "Video",
        "audio": "Audio",
        "attachment": "Lampiran",
        "steer_not_applied": "Tambahan ini tidak diterapkan. Kirim sebagai pesan baru.",
        "previous_stop_failed": "Tugas sebelumnya gagal berhenti. Pesan ini belum diproses.",
        "missing_command_body": "Masukkan pesan setelah /{command}.",
        "unexpected_stop_arguments": (
            "Gunakan /stop untuk berhenti, /stop all untuk juga mengosongkan "
            "antrean, atau /cancel #N untuk satu pesan."
        ),
        "invalid_queue_command": "Lihat nomor di /queue, lalu gunakan /cancel #N atau /sendnow #N.",
        "unknown_input": "Pesan tidak ada dalam antrean. Periksa dengan /queue.",
        "no_active_run": "Tidak ada tugas aktif.",
        "stale_run": "Tugas yang dituju telah selesai.",
        "run_not_accepting_steering": "Tugas ini tidak dapat menerima tambahan.",
        "run_control_denied": "Anda tidak dapat mengontrol tugas dari percakapan ini.",
        "stop_failed": "Gagal menghentikan tugas.",
        "run_already_stopping": "Tugas sedang dihentikan. Harap tunggu.",
        "workspace_unavailable": "Ruang kerja tidak tersedia. Kirim ulang pesan nanti.",
        "capacity": "Pesan tidak diterima. Coba lagi nanti.",
        "upload_full": "Lampiran ditolak. Kirim keterangan berkas sebelumnya terlebih dahulu.",
        "input_too_large": "Pesan terlalu besar. Persingkat atau kirim tautan berkas.",
        "inbox_full": "Antrean penuh. Pesan ditolak. Lihat /queue atau batalkan dengan /cancel #N.",
    },
    "vi": {
        "queued": "Tin nhắn #{number} {preview}đã vào hàng đợi.",
        "preview": "“{text}” ",
        "view": "Xem hàng đợi",
        "send": "Gửi ngay",
        "cancel": "Hủy tin này",
        "empty": "Bạn không có tin nhắn nào trong hàng đợi.",
        "list": "Hàng đợi của bạn ({count})",
        "stop": "Dừng tác vụ hiện tại",
        "clear": "Xóa hàng đợi",
        "commands": "Lệnh (N là số thứ tự tin nhắn)",
        "stop_all": "Dừng tác vụ hiện tại và xóa hàng đợi",
        "steer": "Đã nhận thông tin bổ sung cho tác vụ hiện tại.",
        "cancelled": "Số tin nhắn đã hủy trong hàng đợi: {count}.",
        "stopping": "Đang dừng tác vụ hiện tại.",
        "stopped": "Đã dừng tác vụ hiện tại.",
        "continuing": "Các tin nhắn trong hàng đợi vẫn sẽ được xử lý.",
        "image": "Ảnh",
        "file": "Tệp",
        "video": "Video",
        "audio": "Âm thanh",
        "attachment": "Tệp đính kèm",
        "steer_not_applied": "Chưa áp dụng được nội dung bổ sung. Hãy gửi thành tin nhắn mới.",
        "previous_stop_failed": "Không dừng được tác vụ trước. Tin nhắn này chưa được xử lý.",
        "missing_command_body": "Nhập nội dung sau /{command}.",
        "unexpected_stop_arguments": (
            "Dùng /stop để dừng tác vụ, /stop all để xóa cả hàng đợi hoặc "
            "/cancel #N để hủy một tin."
        ),
        "invalid_queue_command": "Xem số bằng /queue rồi dùng /cancel #N hoặc /sendnow #N.",
        "unknown_input": "Không tìm thấy tin nhắn trong hàng đợi. Xem lại bằng /queue.",
        "no_active_run": "Không có tác vụ đang chạy.",
        "stale_run": "Tác vụ đã kết thúc.",
        "run_not_accepting_steering": "Tác vụ này không thể nhận tin bổ sung.",
        "run_control_denied": "Bạn không thể điều khiển tác vụ từ cuộc trò chuyện này.",
        "stop_failed": "Không dừng được tác vụ.",
        "run_already_stopping": "Tác vụ đang dừng. Vui lòng đợi.",
        "workspace_unavailable": "Không gian làm việc chưa sẵn sàng. Vui lòng gửi lại sau.",
        "capacity": "Chưa thể nhận tin nhắn. Vui lòng thử lại sau.",
        "upload_full": "Chưa nhận tệp đính kèm. Hãy gửi mô tả cho các tệp trước.",
        "input_too_large": "Tin nhắn quá lớn. Hãy rút gọn hoặc gửi liên kết tệp.",
        "inbox_full": "Hàng đợi đã đầy. Tin nhắn chưa được nhận. Xem bằng /queue hoặc hủy bằng /cancel #N.",
    },
}


def _messages(language: str) -> dict[str, str]:
    locale = language.lower().replace("_", "-").split("-")[0]
    return _MESSAGES.get(locale, _MESSAGES["en"])


def _preview(envelope: SessionInput, labels, private: bool, limit: int) -> str:
    """Only quote private text. Media previews never contain URLs or filenames."""
    text = ""
    media = Counter()
    for message in envelope.payload.messages:
        for part in message.content:
            if part.type != "text":
                media[part.type] += 1
            elif private and not text and part.text:
                text = " ".join(part.text[:limit].split())
                if len(part.text) > limit:
                    text += "…"
    parts = [text] if text else []
    parts.extend(
        f"{labels.get(kind, labels['attachment'])} × {count}"
        for kind, count in media.items()
    )
    return " · ".join(parts)


def _queue_help(labels, number: str | None = None) -> str:
    """Keep commands together and let the client wrap them to screen width."""
    target = "N" if number is None else number
    commands = []
    if number is not None:
        commands.append(f"/queue {labels['view']}")
    commands.append(f"/sendnow #{target} {labels['send']}")
    commands.append(f"/cancel #{target} {labels['cancel']}")
    if number is None:
        commands.append(f"/cancel all {labels['clear']}")
    commands.append(f"/stop {labels['stop']}")
    commands.append(f"/stop all {labels['stop_all']}")
    return " | ".join(commands)


def admission_feedback(
    envelope: SessionInput,
    receipt: InputReceipt,
    language: str,
) -> str | None:
    """Acknowledge explicit corrections and numbered pending work once."""
    labels = _messages(language)
    if envelope.intent == "steer" and receipt.disposition == "steer_accepted":
        return labels["steer"]
    number = receipt.queue_number
    if (
        receipt.disposition != "followup_queued"
        or number is None
        or receipt.status != "pending"
    ):
        return None
    preview = ""
    if envelope.route.is_private:
        text = _preview(envelope, labels, True, 24)
        if text:
            preview = labels["preview"].format(text=text)
    label = queue_label(number)
    line = labels["queued"].format(number=label, preview=preview)
    # A single newline is a soft break in Markdown-based channels.
    return f"{line}\n\n{_queue_help(labels, label)}"


def queue_feedback(action, receipt, items, private, language):
    labels = _messages(language)
    if action == "list":
        if not items:
            return labels["empty"]
        lines = [labels["list"].format(count=len(items))]
        for item in items:
            preview = _preview(item.envelope, labels, private, 64)
            label = queue_label(item.receipt.queue_number)
            lines.append(f"#{label} {preview}".rstrip())
        return "\n\n".join([*lines, labels["commands"], _queue_help(labels)])
    if action == "promote":
        return None
    result = labels["cancelled"].format(count=len(items))
    if receipt.disposition == "stopped":
        return labels["stopping"] + "\n" + result
    if receipt.reason:
        return (
            result
            + "\n"
            + session_command_error(None, receipt.reason, language)
        )
    return result


def stop_feedback(continuing, language):
    labels = _messages(language)
    if continuing:
        return labels["stopped"] + "\n" + labels["continuing"]
    return labels["stopped"]


def session_command_error(command, reason, language):
    labels = _messages(language)
    if command and reason == "missing_command_body":
        return labels[reason].format(command=command[0])
    if reason == "unauthorized_source":
        reason = "run_control_denied"
    elif reason == "busy":
        reason = "run_already_stopping"
    return labels.get(reason, labels["capacity"])
