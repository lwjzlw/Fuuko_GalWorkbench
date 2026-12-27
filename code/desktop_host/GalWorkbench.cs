using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace GalWorkbenchNative
{
    internal static class Program
    {
        internal static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 16000000 };
        internal static readonly string Home = AppDomain.CurrentDomain.BaseDirectory;
        internal static readonly string Root = Path.GetFullPath(Path.Combine(Home, ".."));
        internal static readonly string Script = Path.Combine(Root, "code", "gal_app.py");
        internal static readonly string Resources = Path.Combine(Root, "resources");

        [DllImport("shell32.dll", CharSet = CharSet.Unicode)] static extern int SetCurrentProcessExplicitAppUserModelID(string id);
        [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr handle);
        [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr handle, int command);

        [STAThread]
        static int Main(string[] args)
        {
            bool diagnostic = args.Length != 0;
            string report = null;
            try
            {
                if (diagnostic)
                {
                    if ((args[0] != "--check" && args[0] != "--ensure") ||
                        !(args.Length == 1 || (args.Length == 3 && args[1] == "--report")))
                        throw new ArgumentException("Usage: GalWorkbench.exe [--check|--ensure [--report FILE]]");
                    if (args.Length == 3) report = args[2];
                }
                if (!File.Exists(Script) || !File.Exists(Path.Combine(Root, "workbench.json")))
                    throw new InvalidOperationException("请完整解压 Gal 工作台并保留 host 子目录。");
                string version = CoreWebView2Environment.GetAvailableBrowserVersionString();
                Uri origin = Backend.Runtime();
                if (origin == null && (!diagnostic || args[0] == "--ensure")) origin = Backend.Ensure();
                if (diagnostic)
                {
                    if (origin == null) Backend.Python();
                    WriteObject(report, new { ok = true, running = origin != null, webview2_runtime = version });
                    return 0;
                }
                string workspace = Backend.WorkspaceId();
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                SetCurrentProcessExplicitAppUserModelID("Fuuko.GalWorkbench." + workspace);
                bool created;
                using (var mutex = new Mutex(true, "Local\\Fuuko.GalWorkbench.Native." + workspace, out created))
                {
                    if (!created)
                    {
                        foreach (var process in Process.GetProcessesByName("GalWorkbench"))
                        using (process)
                        {
                            try
                            {
                                if (process.Id == Process.GetCurrentProcess().Id || process.MainWindowHandle == IntPtr.Zero ||
                                    !SamePath(process.MainModule.FileName, Application.ExecutablePath)) continue;
                                ShowWindow(process.MainWindowHandle, 9);
                                SetForegroundWindow(process.MainWindowHandle);
                                return 0;
                            }
                            catch (InvalidOperationException) { }
                            catch (System.ComponentModel.Win32Exception) { }
                        }
                        throw new InvalidOperationException("工作台正在启动，请稍候再打开。");
                    }
                    using (var form = new WorkbenchForm(origin, workspace)) Application.Run(form);
                    mutex.ReleaseMutex();
                }
                return 0;
            }
            catch (Exception error)
            {
                if (diagnostic)
                {
                    try { WriteObject(report, new { ok = false, error = error.Message }); } catch (Exception) { }
                }
                else MessageBox.Show(error.Message + "\n可用 Start.cmd 和浏览器打开工作台。", "Gal 工作台", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
        }

        internal static Dictionary<string, object> ReadObject(string path)
        {
            try { return Json.Deserialize<Dictionary<string, object>>(File.ReadAllText(path, Encoding.UTF8)) ?? new Dictionary<string, object>(); }
            catch (IOException) { return new Dictionary<string, object>(); }
            catch (UnauthorizedAccessException) { return new Dictionary<string, object>(); }
            catch (ArgumentException) { return new Dictionary<string, object>(); }
            catch (InvalidOperationException) { return new Dictionary<string, object>(); }
        }
        internal static string StringValue(Dictionary<string, object> value, string key)
        { object item; return value.TryGetValue(key, out item) && item != null ? Convert.ToString(item) : ""; }
        internal static void WriteObject(string path, object value)
        {
            if (String.IsNullOrEmpty(path)) return;
            path = Path.GetFullPath(path);
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            File.WriteAllText(path, Json.Serialize(value), new UTF8Encoding(false));
        }
        internal static bool SamePath(string a, string b)
        {
            try { return String.Equals(Path.GetFullPath(a).TrimEnd('\\', '/'), Path.GetFullPath(b).TrimEnd('\\', '/'), StringComparison.OrdinalIgnoreCase); }
            catch (Exception) { return false; }
        }
        internal static string Quote(string value)
        {
            var result = new StringBuilder("\""); int slashes = 0;
            foreach (char c in value)
            {
                if (c == '\\') { slashes++; continue; }
                if (c == '"') { result.Append('\\', slashes * 2 + 1); result.Append('"'); slashes = 0; continue; }
                result.Append('\\', slashes); slashes = 0; result.Append(c);
            }
            result.Append('\\', slashes * 2); result.Append('"'); return result.ToString();
        }
    }


    internal static class Backend
    {
        internal static string WorkspaceId()
        {
            var marker = Program.ReadObject(Path.Combine(Program.Resources, "gal_workspace.json"));
            string id = Program.StringValue(marker, "workspace_id");
            Guid value;
            if (Program.StringValue(marker, "app") != "gal-workbench" || !Guid.TryParseExact(id, "D", out value) || value == Guid.Empty)
                throw new InvalidOperationException("工作区尚未就绪。");
            return id;
        }
        internal static string Python()
        {
            string venv = Path.Combine(Program.Root, ".venv", "Scripts", "python.exe");
            if (File.Exists(venv)) return venv;
            foreach (string name in new[] { "py.exe", "python.exe" })
            foreach (string entry in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'))
            {
                string directory = entry.Trim().Trim('"');
                if (!Path.IsPathRooted(directory)) continue;
                string exe = Path.Combine(directory, name);
                if (File.Exists(exe)) return exe;
            }
            throw new InvalidOperationException("没有找到 Python 3.12 或以上版本，请先安装或在工作台根目录配置 .venv。");
        }
        internal static Dictionary<string, object> Health(Uri root)
        {
            if (root.Scheme != "http" || root.Host != "127.0.0.1" || root.Port < 1 || root.UserInfo != "") throw new InvalidOperationException("工作台服务地址必须是本机 HTTP 地址。");
            var request = (HttpWebRequest)WebRequest.Create(new Uri(root, "/api/health"));
            request.Proxy = null; request.AllowAutoRedirect = false; request.Timeout = 1500; request.ReadWriteTimeout = 1500;
            using (var response = (HttpWebResponse)request.GetResponse())
            using (var input = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
            { if (response.StatusCode != HttpStatusCode.OK) throw new InvalidOperationException("工作台未就绪。"); return Program.Json.Deserialize<Dictionary<string, object>>(input.ReadToEnd()); }
        }

        internal static Uri Runtime()
        {
            try
            {
                string workspace = WorkspaceId();
                var runtime = Program.ReadObject(Path.Combine(Program.Resources, "desktop", "runtime.json"));
                string address = Program.StringValue(runtime, "url");
                if (!Regex.IsMatch(address, @"\Ahttp://127\.0\.0\.1:[1-9][0-9]{0,4}/\z")) return null;
                var root = new Uri(address);
                string pid = Program.StringValue(runtime, "pid");
                if (!Matches(runtime, workspace) || Convert.ToInt32(pid) <= 0) return null;
                var health = Health(root);
                if (!Matches(health, workspace) || Program.StringValue(health, "pid") != pid) return null;
                return root;
            }
            catch (Exception) { return null; }
        }
        static bool Matches(Dictionary<string, object> data, string workspace)
        {
            return Program.StringValue(data, "app") == "gal-workbench" &&
                   Program.StringValue(data, "workspace_id") == workspace &&
                   Program.SamePath(Program.StringValue(data, "tools"), Program.Root);
        }
        internal static Uri Ensure()
        {
            string python = Python();
            string prefix = String.Equals(Path.GetFileName(python), "py.exe", StringComparison.OrdinalIgnoreCase) ? "-3 " : "";
            var start = new ProcessStartInfo(python, prefix + "-B -X utf8 " + Program.Quote(Program.Script) + " --no-window open")
            { WorkingDirectory = Program.Root, UseShellExecute = false, CreateNoWindow = true, WindowStyle = ProcessWindowStyle.Hidden };
            using (var process = Process.Start(start))
            {
                var deadline = DateTime.UtcNow.AddSeconds(65);
                while (DateTime.UtcNow < deadline)
                {
                    Uri live = Runtime();
                    if (live != null) return live;
                    if (process.HasExited && process.ExitCode != 0)
                        throw new InvalidOperationException("启动失败。请检查 Python 环境以及 resources/desktop/server.log。");
                    Thread.Sleep(300);
                }
            }
            throw new TimeoutException("工作台服务未就绪，请稍后重试。");
        }
    }

    internal sealed class WorkbenchForm : Form
    {
        readonly Uri origin;
        readonly string workspace;
        readonly WebView2 web = new WebView2 { Dock = DockStyle.Fill };
        readonly Label status = new Label();
        internal WorkbenchForm(Uri root, string id)
        {
            origin = root; workspace = id;
            Text = "Gal 工作台"; Width = 1380; Height = 920; MinimumSize = new Size(900, 650);
            StartPosition = FormStartPosition.CenterScreen; BackColor = Color.FromArgb(246, 247, 250);
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            status.Dock = DockStyle.Fill; status.TextAlign = ContentAlignment.MiddleCenter; status.Font = new Font("Microsoft YaHei UI", 12);
            status.Text = "正在打开 Gal 工作台…"; Controls.Add(status); Controls.Add(web); status.BringToFront();
            Shown += async delegate { await Initialize(); };
        }
        async Task Initialize()
        {
            try
            {
                string profile = Path.Combine(Program.Resources, "desktop", "profile", workspace);
                var environment = await CoreWebView2Environment.CreateAsync(null, profile, null);
                if (IsDisposed) return;
                await web.EnsureCoreWebView2Async(environment);
                if (IsDisposed) return;
                web.CoreWebView2.Settings.IsStatusBarEnabled = false;
                web.CoreWebView2.Settings.AreHostObjectsAllowed = false;
                web.CoreWebView2.NavigationStarting += delegate(object sender, CoreWebView2NavigationStartingEventArgs e) { if (!OwnPage(e.Uri)) e.Cancel = true; };
                web.CoreWebView2.NewWindowRequested += delegate(object sender, CoreWebView2NewWindowRequestedEventArgs e)
                {
                    e.Handled = true;
                    if (OwnPage(e.Uri)) web.CoreWebView2.Navigate(e.Uri);
                    else if (e.IsUserInitiated && Regex.IsMatch(e.Uri ?? "", @"\Ahttps://vndb\.org/v[0-9]+\z"))
                    {
                        try { Process.Start(new ProcessStartInfo(e.Uri) { UseShellExecute = true }); }
                        catch (System.ComponentModel.Win32Exception) { MessageBox.Show("无法打开默认浏览器。"); }
                    }
                };
                web.CoreWebView2.NavigationCompleted += delegate(object sender, CoreWebView2NavigationCompletedEventArgs e)
                {
                    if (e.IsSuccess) web.BringToFront();
                    else { status.Text = "工作台页面加载失败。请关闭窗口后重新打开。"; status.BringToFront(); }
                };
                web.CoreWebView2.Navigate(origin.AbsoluteUri);
            }
            catch (Exception error) { if (!IsDisposed) { status.Text = error.Message; status.BringToFront(); } }
        }
        bool OwnPage(string address)
        {
            Uri value;
            return Uri.TryCreate(address, UriKind.Absolute, out value) && value.Scheme == "http" &&
                value.Host == "127.0.0.1" && value.Port == origin.Port && String.IsNullOrEmpty(value.UserInfo);
        }
    }
}
