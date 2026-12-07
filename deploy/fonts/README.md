# 公文常用字体

离线镜像通过 fontconfig（`fc-cache` / `fc-list` / `fc-match`）安装的三个真实字体，供 LibreOffice、pandoc、python-docx 等工具渲染公文格式文档。

| 文件 | 字体族（`fc-scan %{family}`） | PostScript 名 | 用途 |
| --- | --- | --- | --- |
| `FangSong_GB2312.ttf` | `FangSong_GB2312,仿宋_GB2312` | `FangSong_GB2312` | 正文（仿宋 GB2312，三号） |
| `FZXiaoBiaoSong.ttf` | `FZXiaoBiaoSong-B05S,方正小标宋简体` | `FZXBSJW--GB1-0` | 标题（方正小标宋简体，二号） |
| `KaiTi_GB2312.ttf` | `KaiTi_GB2312,楷体_GB2312` | `KaiTi_GB2312` | 二级标题等（楷体 GB2312） |

来源：[上海对外经贸大学 IT 服务中心《常用字体（方正小标宋简体、仿宋GB2312、楷体GB2312）下载》](https://itc.suibe.edu.cn/2024/0319/c16967a168678/page.htm)，文件托管在 `cloud.suibe.edu.cn`。

**黑体（SimHei）、宋体（SimSun）等没有提供字体文件，镜像里也不做替身映射**（按需求"黑体没有就算了"）。`deploy/config/fonts-gov.conf` 只对上面三个字体的常见别名写法做映射，不会把缺失字体伪装成已安装。若以后拿到授权字体文件，把 `*.ttf` 放进本目录、必要时在 `fonts-gov.conf` 里补一条 alias 后重新构建即可。

## 重新下载

云盘签名 URL 会过期，所以 Dockerfile 不硬编码下载链接；`deploy/fonts/download.sh` 通过云盘自身的 JSON API 现场解析：

```bash
bash deploy/fonts/download.sh
```

脚本会校验文件头确实是 TTF/OTF，避免把错误页当成字体。构建前需要保证本目录下存在 `*.ttf`（Dockerfile 里 `COPY deploy/fonts/*.ttf`）。本目录的 `.gitignore` 会忽略字体二进制，`git add` 不会把它们带进仓库；`.dockerignore` 则允许 `.ttf` 进入构建上下文。

## 授权提示

这几个字体是方正 / 中易的商业字体，学校页面提供的是面向本校 Windows 安装的下载。字体二进制文件**不提交到 git**（保持 untracked），请在遵守字体授权、确认分发范围后再决定是否把镜像推送到仓库或提交字体文件。

`.dockerignore` 忽略 `*.md`，本 README 不会进入构建上下文；字体 `.ttf` 会被正常 COPY。
