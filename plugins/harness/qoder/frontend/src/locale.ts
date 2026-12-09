import { commonHarnessMessages } from "../../../_shared/ui/locale";

export const messages = {
  zh: {
    ...commonHarnessMessages["zh"],
    hint: "Qoder 账户或 PAT · 智能体工作区",
    account: "Qoder 账户",
    binary: "Qoder 可执行文件",
    binaryHelp:
      "留空将优先使用 Python SDK 自带的 qodercli，也会自动检测已有安装。手动填写时请输入可执行文件本身的完整路径：macOS/Linux 下为 qodercli，Windows 下为 qodercli.exe。QwenPaw 也会读取 QODERCLI_PATH 和后端进程的 PATH。",
    binaryPlaceholder: "自动检测，或粘贴 qodercli 可执行文件路径",
    detected: "已检测到 Qoder",
    notFound:
      "未检测到 Qoder runtime。请安装 qwenpaw[qoder]，或提供 qodercli。",
    authHint:
      "点击连接会打开 Qoder 浏览器登录；也可以在终端运行 qodercli login，或在启动后端前设置 QODER_PERSONAL_ACCESS_TOKEN。",
    connect: "连接 Qoder",
  },
  ja: {
    ...commonHarnessMessages["ja"],
    hint: "Qoder アカウントまたは PAT · エージェントワークスペース",
    account: "Qoder アカウント",
    binary: "Qoder 実行ファイル",
    binaryHelp:
      "空欄の場合は Python SDK 同梱の qodercli を優先し、既存のインストールも自動検出します。手動指定では macOS/Linux の qodercli または Windows の qodercli.exe へのフルパスを入力してください。QODERCLI_PATH とバックエンドの PATH も参照します。",
    binaryPlaceholder: "自動検出、または qodercli のパスを貼り付け",
    detected: "Qoder を検出しました",
    notFound:
      "Qoder runtime が見つかりません。qwenpaw[qoder] をインストールするか、qodercli を指定してください。",
    authHint:
      "接続すると Qoder のブラウザログインが開きます。qodercli login の実行、またはバックエンド起動前の QODER_PERSONAL_ACCESS_TOKEN 設定も利用できます。",
    connect: "Qoder に接続",
  },
  ru: {
    ...commonHarnessMessages["ru"],
    hint: "Учётная запись Qoder или PAT · Рабочая область агента",
    account: "Учётная запись Qoder",
    binary: "Исполняемый файл Qoder",
    binaryHelp:
      "Оставьте поле пустым, чтобы использовать qodercli из Python SDK или найти установленную версию. При ручной настройке укажите полный путь к qodercli в macOS/Linux или qodercli.exe в Windows. QwenPaw также читает QODERCLI_PATH и PATH бэкенда.",
    binaryPlaceholder: "Автоопределение или путь к qodercli",
    detected: "Qoder обнаружен",
    notFound:
      "Среда выполнения Qoder не найдена. Установите qwenpaw[qoder] или укажите qodercli.",
    authHint:
      "Подключение откроет вход Qoder в браузере. Также можно выполнить qodercli login или задать QODER_PERSONAL_ACCESS_TOKEN перед запуском бэкенда.",
    connect: "Подключить Qoder",
  },
  en: {
    ...commonHarnessMessages["en"],
    hint: "Qoder account or PAT · Agent workspace",
    account: "Qoder account",
    binary: "Qoder executable",
    binaryHelp:
      "Leave blank to use the qodercli bundled with the Python SDK or detect an existing installation. Otherwise enter the full path to qodercli on macOS/Linux or qodercli.exe on Windows. QwenPaw also reads QODERCLI_PATH and the backend PATH.",
    binaryPlaceholder: "Auto-detect, or paste the qodercli executable path",
    detected: "Qoder detected",
    notFound:
      "Qoder runtime not found. Install qwenpaw[qoder] or provide qodercli.",
    authHint:
      "Connect opens Qoder browser login. You can also run qodercli login or set QODER_PERSONAL_ACCESS_TOKEN before starting the backend.",
    connect: "Connect to Qoder",
  },
  "pt-br": {
    ...commonHarnessMessages["pt-br"],
    hint: "Conta Qoder ou PAT · Workspace do agente",
    account: "Conta do Qoder",
    binary: "Executável do Qoder",
    binaryHelp:
      "Deixe em branco para usar o qodercli incluído no SDK Python ou detectar uma instalação existente. Se preencher, informe o caminho completo para qodercli no macOS/Linux ou qodercli.exe no Windows. O QwenPaw também lê QODERCLI_PATH e o PATH do backend.",
    binaryPlaceholder:
      "Detectar automaticamente ou colar o caminho do qodercli",
    detected: "Qoder detectado",
    notFound:
      "O runtime do Qoder não foi encontrado. Instale qwenpaw[qoder] ou forneça o qodercli.",
    authHint:
      "Conectar abre o login do Qoder no navegador. Você também pode executar qodercli login ou definir QODER_PERSONAL_ACCESS_TOKEN antes de iniciar o backend.",
    connect: "Conectar ao Qoder",
  },
  vi: {
    ...commonHarnessMessages["vi"],
    hint: "Tài khoản Qoder hoặc PAT · Không gian làm việc của tác nhân",
    account: "Tài khoản Qoder",
    binary: "Tệp thực thi Qoder",
    binaryHelp:
      "Để trống để dùng qodercli đi kèm SDK Python hoặc phát hiện bản cài đặt hiện có. Nếu nhập thủ công, hãy nhập đường dẫn đầy đủ tới qodercli trên macOS/Linux hoặc qodercli.exe trên Windows. QwenPaw cũng đọc QODERCLI_PATH và PATH của backend.",
    binaryPlaceholder: "Tự động phát hiện hoặc dán đường dẫn qodercli",
    detected: "Đã phát hiện Qoder",
    notFound:
      "Không tìm thấy runtime Qoder. Hãy cài đặt qwenpaw[qoder] hoặc cung cấp qodercli.",
    authHint:
      "Kết nối sẽ mở đăng nhập Qoder trong trình duyệt. Bạn cũng có thể chạy qodercli login hoặc đặt QODER_PERSONAL_ACCESS_TOKEN trước khi khởi động backend.",
    connect: "Kết nối với Qoder",
  },
  id: {
    ...commonHarnessMessages["id"],
    hint: "Akun Qoder atau PAT · Ruang kerja agen",
    account: "Akun Qoder",
    binary: "File executable Qoder",
    binaryHelp:
      "Kosongkan untuk memakai qodercli yang disertakan dalam SDK Python atau mendeteksi instalasi yang ada. Jika diisi, masukkan path lengkap ke qodercli di macOS/Linux atau qodercli.exe di Windows. QwenPaw juga membaca QODERCLI_PATH dan PATH backend.",
    binaryPlaceholder: "Deteksi otomatis atau tempel path qodercli",
    detected: "Qoder terdeteksi",
    notFound:
      "Runtime Qoder tidak ditemukan. Instal qwenpaw[qoder] atau sediakan qodercli.",
    authHint:
      "Hubungkan akan membuka login Qoder di browser. Anda juga dapat menjalankan qodercli login atau mengatur QODER_PERSONAL_ACCESS_TOKEN sebelum memulai backend.",
    connect: "Hubungkan ke Qoder",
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
