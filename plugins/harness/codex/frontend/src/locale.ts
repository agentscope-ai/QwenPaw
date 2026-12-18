import { commonHarnessMessages } from "../../../_shared/ui/locale";

export const messages = {
  zh: {
    ...commonHarnessMessages["zh"],
    hint: "ChatGPT OAuth · 智能体工作区",
    account: "Codex 账户",
    binary: "Codex 可执行文件",
    runtimeSources: {
      configured: "指定路径",
      environment: "CODEX_BINARY",
      path: "PATH",
      standalone: "本机安装",
      "python-sdk": "Python SDK",
    },
    binaryHelp:
      "留空时先检查 CODEX_BINARY、后端 PATH 和本机独立安装目录，最后才用 Python SDK 随附的 CLI。手动填写时请输入 macOS/Linux 下的 codex 或 Windows 下的 codex.exe 完整路径。不支持 ChatGPT App 或编辑器扩展内置的二进制。",
    binaryPlaceholder: "自动检测，或粘贴 codex 可执行文件路径",
    detected: "已检测到 Codex",
    notFound:
      "未找到 Codex。请检查指定路径、安装独立 CLI，或清空路径后修复插件。",
    authHint: "也可以在终端运行 codex login --with-api-key 完成 API Key 认证。",
    connect: "使用 ChatGPT 连接",
  },
  ja: {
    ...commonHarnessMessages["ja"],
    hint: "ChatGPT OAuth · エージェントワークスペース",
    account: "Codex アカウント",
    binary: "Codex 実行ファイル",
    runtimeSources: {
      configured: "指定パス",
      environment: "CODEX_BINARY",
      path: "PATH",
      standalone: "ローカル",
      "python-sdk": "Python SDK",
    },
    binaryHelp:
      "空欄の場合は CODEX_BINARY、バックエンドの PATH、単独インストール先、Python SDK 付属の CLI の順に確認します。手動で指定する場合は、macOS/Linux の codex または Windows の codex.exe のフルパスを入力してください。ChatGPT App やエディター拡張機能に内蔵されたバイナリはサポートされません。",
    binaryPlaceholder: "自動検出、または Codex 実行ファイルのパスを貼り付け",
    detected: "Codex を検出しました",
    notFound:
      "Codex が見つかりません。パスを確認するか、CLI をインストールするか、パスを空にしてプラグインを修復してください。",
    authHint:
      "ターミナルで codex login --with-api-key を実行して認証することもできます。",
    connect: "ChatGPTで接続",
  },
  ru: {
    ...commonHarnessMessages["ru"],
    hint: "ChatGPT OAuth · Рабочая область агента",
    account: "Учётная запись Codex",
    binary: "Исполняемый файл Codex",
    runtimeSources: {
      configured: "Указанный путь",
      environment: "CODEX_BINARY",
      path: "PATH",
      standalone: "Локальная установка",
      "python-sdk": "Python SDK",
    },
    binaryHelp:
      "Если поле пустое, проверяются CODEX_BINARY, PATH сервера и отдельная установка, затем CLI из Python SDK. При ручной настройке укажите полный путь к codex в macOS/Linux или codex.exe в Windows. Встроенные бинарные файлы приложения ChatGPT и расширений редактора не поддерживаются.",
    binaryPlaceholder: "Автоопределение или путь к исполняемому файлу Codex",
    detected: "Codex обнаружен",
    notFound:
      "Codex не найден. Проверьте путь, установите CLI или очистите путь и восстановите плагин.",
    authHint:
      "Также можно выполнить аутентификацию в терминале: codex login --with-api-key",
    connect: "Подключить через ChatGPT",
  },
  en: {
    ...commonHarnessMessages["en"],
    hint: "ChatGPT OAuth · Agent workspace",
    account: "Codex account",
    binary: "Codex executable",
    runtimeSources: {
      configured: "Configured path",
      environment: "CODEX_BINARY",
      path: "PATH",
      standalone: "Local install",
      "python-sdk": "Python SDK",
    },
    binaryHelp:
      "Leave blank to check CODEX_BINARY, the backend PATH and standalone install locations before the Python SDK fallback. Otherwise enter the full path to codex on macOS/Linux or codex.exe on Windows. Binaries inside the ChatGPT app or editor extensions are not supported.",
    binaryPlaceholder: "Auto-detect, or paste the Codex executable path",
    detected: "Codex detected",
    notFound:
      "Codex not found. Check the configured path, install a standalone CLI, or clear the path and repair the plugin.",
    authHint:
      "You can also authenticate in a terminal with: codex login --with-api-key",
    connect: "Connect with ChatGPT",
  },
  "pt-br": {
    ...commonHarnessMessages["pt-br"],
    hint: "ChatGPT OAuth · Workspace do agente",
    account: "Conta do Codex",
    binary: "Executável do Codex",
    runtimeSources: {
      configured: "Caminho definido",
      environment: "CODEX_BINARY",
      path: "PATH",
      standalone: "Instalação local",
      "python-sdk": "Python SDK",
    },
    binaryHelp:
      "Deixe em branco para verificar CODEX_BINARY, o PATH do servidor e a instalação local antes do CLI do SDK Python. Se preencher, informe o caminho completo para codex no macOS/Linux ou codex.exe no Windows. Binários internos do aplicativo ChatGPT ou de extensões do editor não são compatíveis.",
    binaryPlaceholder:
      "Detectar automaticamente ou colar o caminho do executável Codex",
    detected: "Codex detectado",
    notFound:
      "Codex não encontrado. Verifique o caminho, instale a CLI ou limpe o caminho e repare o plugin.",
    authHint:
      "Você também pode autenticar no terminal com: codex login --with-api-key",
    connect: "Conectar com o ChatGPT",
  },
  vi: {
    ...commonHarnessMessages["vi"],
    hint: "ChatGPT OAuth · Không gian làm việc của tác nhân",
    account: "Tài khoản Codex",
    binary: "Tệp thực thi Codex",
    runtimeSources: {
      configured: "Đường dẫn đã đặt",
      environment: "CODEX_BINARY",
      path: "PATH",
      standalone: "Cài đặt cục bộ",
      "python-sdk": "Python SDK",
    },
    binaryHelp:
      "Để trống để kiểm tra CODEX_BINARY, PATH của máy chủ và bản cài đặt độc lập trước khi dùng CLI của Python SDK. Nếu nhập thủ công, hãy nhập đường dẫn đầy đủ tới codex trên macOS/Linux hoặc codex.exe trên Windows. Không hỗ trợ tệp thực thi tích hợp trong ứng dụng ChatGPT hoặc tiện ích mở rộng trình soạn thảo.",
    binaryPlaceholder:
      "Tự động phát hiện hoặc dán đường dẫn tệp thực thi Codex",
    detected: "Đã phát hiện Codex",
    notFound:
      "Không tìm thấy Codex. Hãy kiểm tra đường dẫn, cài CLI độc lập hoặc xóa đường dẫn và sửa plugin.",
    authHint:
      "Bạn cũng có thể xác thực trong terminal bằng: codex login --with-api-key",
    connect: "Kết nối với ChatGPT",
  },
  id: {
    ...commonHarnessMessages["id"],
    hint: "ChatGPT OAuth · Ruang kerja agen",
    account: "Akun Codex",
    binary: "File executable Codex",
    runtimeSources: {
      configured: "Jalur pilihan",
      environment: "CODEX_BINARY",
      path: "PATH",
      standalone: "Instalasi lokal",
      "python-sdk": "Python SDK",
    },
    binaryHelp:
      "Kosongkan untuk memeriksa CODEX_BINARY, PATH backend, dan instalasi lokal sebelum memakai CLI dari Python SDK. Jika diisi, masukkan path lengkap ke codex di macOS/Linux atau codex.exe di Windows. Biner bawaan aplikasi ChatGPT atau ekstensi editor tidak didukung.",
    binaryPlaceholder: "Deteksi otomatis atau tempel path executable Codex",
    detected: "Codex terdeteksi",
    notFound:
      "Codex tidak ditemukan. Periksa jalur, instal CLI mandiri, atau kosongkan jalur lalu perbaiki plugin.",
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
