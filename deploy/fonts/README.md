# 镜像内置字体

离线镜像（`deploy/Dockerfile.offline`）通过 fontconfig（`fc-cache` / `fc-list` / `fc-match`）安装下列**真实**字体文件，供 LibreOffice、pandoc、python-docx 等工具渲染公文与 Office 文档。默认的 `deploy/Dockerfile` 不安装它们。

## 公文字体

| 文件 | 字体族（`fc-scan %{family}`） | PostScript 名 | 用途 |
| --- | --- | --- | --- |
| `FangSong_GB2312.ttf` | `FangSong_GB2312,仿宋_GB2312` | `FangSong_GB2312` | 正文（仿宋 GB2312，三号） |
| `FZXiaoBiaoSong.ttf` | `FZXiaoBiaoSong-B05S,方正小标宋简体` | `FZXBSJW--GB1-0` | 标题（方正小标宋简体，二号） |
| `KaiTi_GB2312.ttf` | `KaiTi_GB2312,楷体_GB2312` | `KaiTi_GB2312` | 二级标题等（楷体 GB2312） |

来源：[上海对外经贸大学 IT 服务中心《常用字体（方正小标宋简体、仿宋GB2312、楷体GB2312）下载》](https://itc.suibe.edu.cn/2024/0319/c16967a168678/page.htm)，文件托管在 `cloud.suibe.edu.cn`。

## Windows 常用字体（黑体 / 宋体 / Arial / Times New Roman）

| 文件 | 字体族 | 用途 |
| --- | --- | --- |
| `SIMHEI.TTF` | `SimHei,黑体` | 公文标题 / 正文（黑体） |
| `simsun.ttc` | `SimSun,宋体` + `NSimSun,新宋体` | 正文（宋体 / 新宋体） |
| `SIMSUNB.TTF` | `SimSun-ExtB` | 宋体扩展 B 区字形（缺字回退用，**不是**宋体粗体） |
| `ARIAL.TTF` / `ARIALBD.TTF` / `ARIALI.TTF` / `ARIALBI.TTF` | `Arial`（Regular / Bold / Italic / Bold Italic） | 西文正文、表格 |
| `ARIBLK.TTF` | `Arial,Arial Black` | 西文标题 |
| `TIMES.TTF` / `TIMESBD.TTF` / `TIMESI.TTF` / `TIMESBI.TTF` | `Times New Roman`（Regular / Bold / Italic / Bold Italic） | 西文正文 |

来源：Windows 字体目录（`C:\Windows\Fonts`，随系统分发的中易 / Monotype 字体文件）。

注意：宋体没有真正的粗体字重，请求 `宋体:bold` 时 fontconfig 仍返回常规体，粗体由渲染器合成；`SIMSUNB.TTF` 提供的是 `SimSun-ExtB` 扩展字形。

## fontconfig 别名与构建期校验

`deploy/config/fonts-gov.conf` 只把常见写法映射到上面这些真实字体（仿宋 / 楷体 / 方正小标宋的各种写法，以及 `黑体`→`SimHei`、`宋体`→`SimSun`、`新宋体`→`NSimSun`），不会把缺失字体伪装成已安装。

Arial / Arial Black / Times New Roman **不声明别名**：镜像里有真实字体，必须优先于 `fonts-liberation` 的度量兼容替身。`deploy/Dockerfile.offline` 在构建期用 `fc-match` 校验所有族名以及 Arial / Times New Roman 的粗体、斜体、粗斜体字重；任何一项解析不到真实字体时构建直接失败。

## 构建

`deploy/Dockerfile.offline` 会把本目录下所有 `*.ttf` / `*.TTF` / `*.otf` / `*.ttc`（大小写不敏感）以 `0644` 安装到 `/usr/share/fonts/truetype/qwenpaw-gw/` 并执行 `fc-cache`，新增字体文件不需要改 Dockerfile。

本分支已经把字体二进制提交进 git，clone 后即可直接构建。若三个公文字体文件缺失，可重新下载：

```bash
bash deploy/fonts/download.sh
```

`.dockerignore` 不排除本目录：本目录下的字体文件会正常进入构建上下文（`README.md` / `download.sh` / `.gitignore` 也会进上下文，但 Dockerfile 只把字体文件装进字体目录，其余文件随临时目录删除）。

## 授权提示

这些字体是方正 / 中易 / Monotype 的商业字体：公文字体来自学校页面的 Windows 安装包，Windows 字体来自系统字体目录。本分支把字体二进制**提交进了 git**，请在遵守字体授权、确认分发范围后再把镜像或仓库推送到外部。
