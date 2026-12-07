import { commonHarnessMessages } from "../../../_shared/ui/locale";

export const messages = {
  zh: {
    ...commonHarnessMessages["zh"],
    hint: "ChatGPT OAuth · 智能体工作区",
    account: "Codex 账户",
    binary: "Codex 可执行文件",
    binaryHelp:
      "留空将优先使用 Python SDK 自带的 Codex CLI，也会自动检测独立安装。手动填写时请输入 macOS/Linux 下的 codex 或 Windows 下的 codex.exe 完整路径。不支持 ChatGPT App 或编辑器扩展内置的二进制。QwenPaw 也会读取 CODEX_BINARY 和后端进程的 PATH。",
    binaryPlaceholder: "自动检测，或粘贴 codex 可执行文件路径",
    detected: "已检测到 Codex",
    notFound:
      "未检测到 Codex runtime。请安装 qwenpaw[codex]，或提供独立 Codex CLI。",
    authHint: "也可以在终端运行 codex login --with-api-key 完成 API Key 认证。",
    connect: "使用 ChatGPT 连接",
  },
  ja: {
    ...commonHarnessMessages["ja"],
    hint: "ChatGPT OAuth · エージェントワークスペース",
    account: "Codex アカウント",
    binary: "Codex 実行ファイル",
    binaryHelp:
      "空欄の場合は Python SDK 付属の Codex CLI を優先し、単独インストールも自動検出します。手動で指定する場合は、macOS/Linux の codex または Windows の codex.exe のフルパスを入力してください。ChatGPT App やエディター拡張機能に内蔵されたバイナリはサポートされません。QwenPaw は CODEX_BINARY とバックエンドの PATH も参照します。",
    binaryPlaceholder: "自動検出、または Codex 実行ファイルのパスを貼り付け",
    detected: "Codex を検出しました",
    notFound:
      "Codex runtime が見つかりません。qwenpaw[codex] をインストールするか、単独の Codex CLI を指定してください。",
    authHint:
      "ターミナルで codex login --with-api-key を実行して認証することもできます。",
    connect: "ChatGPTで接続",
  },
  ru: {
    ...commonHarnessMessages["ru"],
    hint: "ChatGPT OAuth · Рабочая область агента",
    account: "Учётная запись Codex",
    binary: "Исполняемый файл Codex",
    binaryHelp:
      "Оставьте поле пустым, чтобы использовать Codex CLI из Python SDK или найти отдельную установку. При ручной настройке укажите полный путь к codex в macOS/Linux или codex.exe в Windows. Встроенные бинарные файлы приложения ChatGPT и расширений редактора не поддерживаются. QwenPaw также читает CODEX_BINARY и PATH бэкенда.",
    binaryPlaceholder: "Автоопределение или путь к исполняемому файлу Codex",
    detected: "Codex обнаружен",
    notFound:
      "Среда выполнения Codex не найдена. Установите qwenpaw[codex] или укажите отдельный Codex CLI.",
    authHint:
      "Также можно выполнить аутентификацию в терминале: codex login --with-api-key",
    connect: "Подключить через ChatGPT",
  },
  en: {
    ...commonHarnessMessages["en"],
    hint: "ChatGPT OAuth · Agent workspace",
    account: "Codex account",
    binary: "Codex executable",
    binaryHelp:
      "Leave blank to use the Codex CLI bundled with the Python SDK or detect a standalone installation. Otherwise enter the full path to codex on macOS/Linux or codex.exe on Windows. Binaries inside the ChatGPT app or editor extensions are not supported. QwenPaw also reads CODEX_BINARY and the backend PATH.",
    binaryPlaceholder: "Auto-detect, or paste the Codex executable path",
    detected: "Codex detected",
    notFound:
      "Codex runtime not found. Install qwenpaw[codex] or provide a standalone Codex CLI.",
    authHint:
      "You can also authenticate in a terminal with: codex login --with-api-key",
    connect: "Connect with ChatGPT",
  },
  "pt-br": {
    ...commonHarnessMessages["pt-br"],
    hint: "ChatGPT OAuth · Workspace do agente",
    account: "Conta do Codex",
    binary: "Executável do Codex",
    binaryHelp:
      "Deixe em branco para priorizar o Codex CLI incluído no SDK Python e detectar uma instalação independente. Se preencher, informe o caminho completo para codex no macOS/Linux ou codex.exe no Windows. Binários internos do aplicativo ChatGPT ou de extensões do editor não são compatíveis. O QwenPaw também lê CODEX_BINARY e o PATH do backend.",
    binaryPlaceholder:
      "Detectar automaticamente ou colar o caminho do executável Codex",
    detected: "Codex detectado",
    notFound:
      "O runtime do Codex não foi encontrado. Instale qwenpaw[codex] ou forneça um Codex CLI independente.",
    authHint:
      "Você também pode autenticar no terminal com: codex login --with-api-key",
    connect: "Conectar com o ChatGPT",
  },
  vi: {
    ...commonHarnessMessages["vi"],
    hint: "ChatGPT OAuth · Không gian làm việc của tác nhân",
    account: "Tài khoản Codex",
    binary: "Tệp thực thi Codex",
    binaryHelp:
      "Để trống để ưu tiên Codex CLI đi kèm Python SDK và phát hiện bản cài đặt độc lập. Nếu nhập thủ công, hãy nhập đường dẫn đầy đủ tới codex trên macOS/Linux hoặc codex.exe trên Windows. Không hỗ trợ tệp thực thi tích hợp trong ứng dụng ChatGPT hoặc tiện ích mở rộng trình soạn thảo. QwenPaw cũng đọc CODEX_BINARY và PATH của backend.",
    binaryPlaceholder:
      "Tự động phát hiện hoặc dán đường dẫn tệp thực thi Codex",
    detected: "Đã phát hiện Codex",
    notFound:
      "Không tìm thấy runtime Codex. Hãy cài đặt qwenpaw[codex] hoặc cung cấp Codex CLI độc lập.",
    authHint:
      "Bạn cũng có thể xác thực trong terminal bằng: codex login --with-api-key",
    connect: "Kết nối với ChatGPT",
  },
  id: {
    ...commonHarnessMessages["id"],
    hint: "ChatGPT OAuth · Ruang kerja agen",
    account: "Akun Codex",
    binary: "File executable Codex",
    binaryHelp:
      "Kosongkan untuk memprioritaskan Codex CLI bawaan Python SDK dan mendeteksi instalasi mandiri. Jika diisi, masukkan path lengkap ke codex di macOS/Linux atau codex.exe di Windows. Biner bawaan aplikasi ChatGPT atau ekstensi editor tidak didukung. QwenPaw juga membaca CODEX_BINARY dan PATH backend.",
    binaryPlaceholder: "Deteksi otomatis atau tempel path executable Codex",
    detected: "Codex terdeteksi",
    notFound:
      "Runtime Codex tidak ditemukan. Instal qwenpaw[codex] atau sediakan Codex CLI mandiri.",
    authHint:
      "Anda juga dapat melakukan autentikasi di terminal dengan: codex login --with-api-key",
    connect: "Hubungkan dengan ChatGPT",
  },
} as const;

export function localMessages(locale: string) {
  const key = locale.toLowerCase();
  return (
    messages[key as keyof typeof messages] ??
    messages[key.split("-")[0] as keyof typeof messages] ??
    messages.en
  );
}
