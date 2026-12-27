# 组件和内容说明

- Gal 工作台的原创代码按 [MIT 许可](LICENSE)发布。图标使用工作台自身的书页与书签图形。文档截图使用原创示例。
- `GALtest/tools/g00_tool.py` 的 G00 布局与 LZ 解码实现参考了 morkt 的 [GARbro](https://github.com/morkt/GARbro)。保留其 [MIT 许可与版权声明](licenses/GARbro.txt)，可对照[上游许可](https://github.com/morkt/GARbro/blob/master/LICENSE)。发行包不含 GARbro 程序。
- Windows 桌面窗口使用 Microsoft Edge WebView2。构建时从 Microsoft.Web.WebView2 SDK 取用互操作组件和加载器，发行包随附 `host/WebView2-LICENSE.txt`。SDK 和 Runtime 适用各自的许可。构建步骤见[独立窗口说明](code/desktop_host/README.md)。
- Python 和 [Pillow](https://github.com/python-pillow/Pillow) 由使用者在本机安装。OCR 使用 Windows 的语言组件。
- VNDB 资料通过 [VNDB API](https://api.vndb.org/kana) 按需查询。封面、作品名称、游戏文本和商标归相应权利人所有，项目许可不涵盖这些内容。模型服务、第三方工具和用户自行提供的素材适用各自的使用条件。
