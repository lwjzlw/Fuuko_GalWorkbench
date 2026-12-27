# Gal 工作台独立窗口

在 Windows x64 上，用独立窗口打开工作台需要 .NET Framework 4.8、WebView2 Runtime，以及与主程序相同的 Python 环境。若下载的版本已经含有 `host` 文件夹，完整解压后可直接使用其中的 `GalWorkbench.exe`。

窗口只认同一解压目录下的工作台。它会核对本机服务地址、程序所在目录、工作区标识和进程编号。服务尚未启动时，依次查找项目中的 `.venv\Scripts\python.exe`、系统路径中的 `py -3` 和 `python.exe`，通过 `code/gal_app.py --no-window open` 启动后台。浏览器数据保存在本工作台的 `resources/desktop/profile`。访问 VNDB 的作品链接会打开系统默认浏览器。

## 从源码构建

在工作台根目录用 PowerShell 运行下面的命令。重新构建前先关闭独立窗口。

```powershell
.\code\desktop_host\build.ps1
```

构建脚本使用系统自带的 .NET Framework C# 编译器，从 NuGet 获取 Microsoft.Web.WebView2 1.0.4191.47，校验 SHA-256 后提取所需文件。若已有对应版本的包，给脚本加上 `-Package` 并指定本地 `.nupkg` 路径。生成的六个文件位于根目录的 `host` 中。分发时请保留 `WebView2-LICENSE.txt` 及配套 DLL 和配置文件。

## 后台检查

```powershell
.\host\GalWorkbench.exe --check --report .\check.json | Out-Null
Get-Content .\check.json
```

`--check` 不开窗口，也不启动服务。成功时 `ok` 为真，`running` 表明当前目录的服务是否已通过核验。换成 `--ensure` 可在检查时尝试启动服务，命令结束后服务仍会运行。
