import { commonHarnessMessages } from "../../../_shared/ui/locale";

export const messages = {
  zh: {
    ...commonHarnessMessages["zh"],
    chatSettingsHint: "在聊天工具栏选择模型和执行权限。",
    hint: "本机 Claude CLI 账号 · 智能体工作区",
    account: "Claude 账户",
    cliNotice: "Claude Agent SDK 随附专有的 Claude Code CLI。",
    terms: "Anthropic 使用条款",
    binary: "Claude Code 可执行文件",
    runtimeSources: {
      configured: "指定路径",
      path: "PATH",
      standalone: "本机安装",
      bundled: "SDK 随附",
    },
    binaryHelp:
      "留空时先查找本机的 Claude Code，找不到时使用 SDK 随附的版本。也可以指定可执行文件的完整路径。",
    binaryPlaceholder: "自动检测，或粘贴 claude 可执行文件路径",
    detected: "已检测到 Claude Code",
    notFound:
      "未找到 Claude Code 可执行文件。请检查路径，或使用 SDK 自带的 CLI。",
    authHint:
      "在运行 QwenPaw 的设备上使用 claude auth login 登录，或使用 claude auth logout 退出。若 claude 不在 PATH 中，可使用上方检测到的路径。完成后点击“重新检测”。",
    connect: "查看登录步骤",
  },
  en: {
    ...commonHarnessMessages["en"],
    chatSettingsHint:
      "Choose the model and execution permissions in the Chat toolbar.",
    hint: "Local Claude CLI account · Agent workspace",
    account: "Claude account",
    cliNotice: "The Claude Agent SDK bundles the proprietary Claude Code CLI.",
    terms: "Anthropic terms",
    binary: "Claude Code executable",
    runtimeSources: {
      configured: "Custom path",
      path: "PATH",
      standalone: "Local installation",
      bundled: "Bundled with SDK",
    },
    binaryHelp:
      "Leave blank to use a local Claude Code installation if available, then the bundled CLI. Enter a full path to override.",
    binaryPlaceholder: "Auto-detect, or paste the claude executable path",
    detected: "Claude Code detected",
    notFound:
      "Claude Code was not found. Check the path or use the CLI bundled with the SDK.",
    authHint:
      "On the device running QwenPaw, use claude auth login to sign in or claude auth logout to sign out. If claude is not on PATH, use the detected executable path above. Then choose Detect.",
    connect: "View sign-in steps",
  },
  ja: {
    ...commonHarnessMessages["ja"],
    chatSettingsHint: "モデルと実行権限はチャットのツールバーで選択できます。",
    hint: "この端末の Claude CLI アカウント · エージェントのワークスペース",
    account: "Claude アカウント",
    cliNotice: "Claude Agent SDK にはプロプライエタリな Claude Code CLI が同梱されています。",
    terms: "Anthropic の利用規約",
    binary: "Claude Code 実行ファイル",
    runtimeSources: {
      configured: "指定パス",
      path: "PATH",
      standalone: "ローカル",
      bundled: "SDK 同梱",
    },
    binaryHelp:
      "空欄の場合はこの端末の Claude Code を優先し、見つからなければ SDK 同梱の CLI を使用します。フルパスで指定することもできます。",
    binaryPlaceholder: "自動検出、または claude のパスを入力",
    detected: "Claude Code を検出",
    notFound:
      "実行ファイルが見つかりません。パスを確認するか、SDK 同梱の CLI を使用してください。",
    authHint:
      "QwenPaw の端末で claude auth login または claude auth logout を実行してください。PATH にない場合は上記のパスを使い、完了後に再検出してください。",
    connect: "ログイン手順を表示",
  },
  ru: {
    ...commonHarnessMessages["ru"],
    chatSettingsHint: "Модель и разрешения выбираются на панели чата.",
    hint: "Локальная учётная запись Claude CLI · Рабочая область агента",
    account: "Учётная запись Claude",
    cliNotice: "В Claude Agent SDK входит проприетарный Claude Code CLI.",
    terms: "Условия Anthropic",
    binary: "Исполняемый файл Claude Code",
    runtimeSources: {
      configured: "Указанный путь",
      path: "PATH",
      standalone: "Локальная установка",
      bundled: "Из SDK",
    },
    binaryHelp:
      "Если путь не указан, сначала ищется локальная установка Claude Code, затем CLI из SDK. Можно указать полный путь к файлу.",
    binaryPlaceholder: "Автопоиск или путь к claude",
    detected: "Claude Code обнаружен",
    notFound: "Проверьте путь к Claude Code или используйте CLI из SDK.",
    authHint:
      "На устройстве с QwenPaw выполните claude auth login для входа или claude auth logout для выхода. Если claude не входит в PATH, используйте путь выше. Затем повторите проверку.",
    connect: "Показать шаги входа",
  },
  "pt-br": {
    ...commonHarnessMessages["pt-br"],
    chatSettingsHint:
      "Escolha o modelo e as permissões na barra de ferramentas do chat.",
    hint: "Conta local da CLI do Claude · Espaço de trabalho do agente",
    account: "Conta do Claude",
    cliNotice: "O Claude Agent SDK inclui a CLI proprietária Claude Code.",
    terms: "Termos da Anthropic",
    binary: "Executável do Claude Code",
    runtimeSources: {
      configured: "Caminho definido",
      path: "PATH",
      standalone: "Instalação local",
      bundled: "Incluída no SDK",
    },
    binaryHelp:
      "Deixe em branco para usar a instalação local do Claude Code ou, se não for encontrada, a CLI do SDK. Você também pode informar o caminho completo.",
    binaryPlaceholder: "Detecção automática ou caminho de claude",
    detected: "Claude Code detectado",
    notFound:
      "Verifique o caminho do Claude Code ou use a CLI incluída no SDK.",
    authHint:
      "No dispositivo com QwenPaw, execute claude auth login para entrar ou claude auth logout para sair. Se claude não estiver no PATH, use o caminho acima. Depois verifique novamente.",
    connect: "Ver etapas de login",
  },
  vi: {
    ...commonHarnessMessages["vi"],
    chatSettingsHint:
      "Chọn mô hình và quyền thực thi trên thanh công cụ trò chuyện.",
    hint: "Tài khoản Claude CLI trên thiết bị · Không gian làm việc của tác tử",
    account: "Tài khoản Claude",
    cliNotice: "Claude Agent SDK bao gồm Claude Code CLI độc quyền.",
    terms: "Điều khoản của Anthropic",
    binary: "Tệp thực thi Claude Code",
    runtimeSources: {
      configured: "Đường dẫn chỉ định",
      path: "PATH",
      standalone: "Cài đặt trên máy",
      bundled: "Đi kèm SDK",
    },
    binaryHelp:
      "Để trống để ưu tiên Claude Code trên máy. Nếu không tìm thấy, sẽ dùng CLI đi kèm SDK. Bạn cũng có thể nhập đường dẫn đầy đủ.",
    binaryPlaceholder: "Tự phát hiện hoặc nhập đường dẫn đến claude",
    detected: "Đã phát hiện Claude Code",
    notFound: "Kiểm tra đường dẫn Claude Code hoặc dùng CLI đi kèm SDK.",
    authHint:
      "Trên thiết bị chạy QwenPaw, chạy claude auth login để đăng nhập hoặc claude auth logout để đăng xuất. Nếu claude không có trong PATH, dùng đường dẫn ở trên rồi kiểm tra lại.",
    connect: "Xem hướng dẫn đăng nhập",
  },
  id: {
    ...commonHarnessMessages["id"],
    chatSettingsHint: "Pilih model dan izin eksekusi dari bilah alat obrolan.",
    hint: "Akun Claude CLI lokal · Ruang kerja agen",
    account: "Akun Claude",
    cliNotice: "Claude Agent SDK menyertakan Claude Code CLI milik eksklusif Anthropic.",
    terms: "Ketentuan Anthropic",
    binary: "Program Claude Code",
    runtimeSources: {
      configured: "Lokasi khusus",
      path: "PATH",
      standalone: "Instalasi lokal",
      bundled: "Bawaan SDK",
    },
    binaryHelp:
      "Kosongkan untuk menggunakan Claude Code lokal. Jika tidak ditemukan, CLI bawaan SDK akan digunakan. Anda juga dapat memasukkan lokasi lengkap program.",
    binaryPlaceholder: "Deteksi otomatis atau lokasi program claude",
    detected: "Claude Code terdeteksi",
    notFound: "Periksa lokasi program Claude Code atau gunakan CLI bawaan SDK.",
    authHint:
      "Pada perangkat QwenPaw, jalankan claude auth login untuk masuk atau claude auth logout untuk keluar. Jika claude tidak ada di PATH, gunakan lokasi di atas. Periksa kembali setelah selesai.",
    connect: "Lihat langkah masuk",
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
