# 从源码运行与打包

日常使用可直接下载 [Windows 发行包](https://github.com/lwjzlw/Fuuko_GalWorkbench/releases/latest)。配置步骤见 [Gal 安装技能](../skills/gal-setup/SKILL.md)。发行包包含桌面窗口，Python 和 Pillow 由本机提供。

## 本机运行

在 Windows x64 上准备 Python 3.12 或更新版本，在可写目录中解压或克隆项目。工作台目录和游戏目录应彼此独立。以下 PowerShell 命令在项目根目录运行。已有符合要求的虚拟环境时，保留现有环境，跳过创建步骤。

```powershell
py -3 --version
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\Start.cmd
```

启动器依次检查项目的 `.venv`、`py -3` 和 `python`，使用第一个达到版本要求的解释器。未构建独立窗口时使用默认浏览器。日文 OCR 需要 Windows 日语文字识别组件和系统的 .NET Framework。切换为简体中文识别时还需要相应语言组件。

只检查后台时，可用以下命令。首次启动会在当前副本的 `resources` 创建独立工作区。工作台会保持运行，之后再打开界面即可复用。检查无需绑定或启动游戏。

```powershell
.\Start.cmd --no-window
'{"op":"status"}' | & .\code\gal-cli.cmd
```

运行项目测试时使用独立环境。检查集以实际包含的测试为准。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s code/tests
```

## 构建桌面窗口

需要 Windows x64、.NET Framework 4.8 的 C# 编译器以及 WebView2 Runtime。构建前请关闭该副本的独立窗口。脚本下载并校验固定版本的 WebView2 SDK，也可使用本机已有的同版包，见[独立窗口说明](../code/desktop_host/README.md)。

```powershell
.\code\desktop_host\build.ps1
.\host\GalWorkbench.exe --check --report .\host-check.json | Out-Null
Get-Content .\host-check.json
```

`ok` 表示检查成功。仅在本副本的后台已运行并通过身份核验时，`running` 才为真。若要在无窗口模式下启动服务并检查，将 `--check` 换成 `--ensure`。

## 生成发行包

请使用已核对的干净 Git 工作副本。先确认 `workbench.json` 的版本与程序一致，并从同一提交构建上一步的桌面窗口。发行包以当前提交为准，暂存及未提交修改均不会写入。唯一额外读取的是 `host` 下面的六个构建产物，包括窗口程序、运行时配置、三份 DLL 与 WebView2 许可。构建脚本不上传文件。

```powershell
git status --short
git rev-parse HEAD
.\.venv\Scripts\python.exe -B -X utf8 scripts\package.py --output .\dist
```

脚本生成 `GalWorkbench-<版本>.zip` 以及同名的 `.zip.sha256` 校验文件，不覆盖已有成品。同一份源码和相同构建产物可重复得到同一归档。ZIP 内只有一个顶层目录 `GalWorkbench`，Windows 批处理文件采用 CRLF 换行。打包时会重新读取并逐件核对 ZIP 内容。

以下示例用于核对当前版本的 SHA-256。

```powershell
$v = (Get-Content .\workbench.json -Raw -Encoding UTF8 | ConvertFrom-Json).version
$file = ".\dist\GalWorkbench-$v.zip"
$expected = (Get-Content "$file.sha256" -Raw).Split(' ')[0]
if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $expected) {
    throw "校验失败，请重新取得发行包。"
}
```

发布前，将 ZIP 解压到新的空目录，复测启动、无窗口状态查询及独立窗口检查。升级已有安装时，先正常退出服务，另存并核验该副本的 `resources` 后再迁移。该目录可能包含游戏库索引、个人设置、阅读记录和浏览器缓存，请勿提交到 Git 或作为发行附件。
