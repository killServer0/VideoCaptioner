// r14: UNINSTALL.exe — tiny launcher placed in the install folder.
// Double-clicking it starts the real Inno Setup uninstaller (unins000.exe, same folder) which
// shows the Chinese uninstall wizard (stop running app if needed -> optional data purge -> cleanup).
// Command-line switches are forwarded, e.g.  UNINSTALL.exe /VERYSILENT /PURGEDATA
// Built with the .NET Framework 4 csc.exe (C# 5 syntax only) by scripts/build_installer.py.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;

[assembly: AssemblyTitle("VideoCaptioner UNINSTALL")]
[assembly: AssemblyDescription("旧日字幕助手 VideoCaptioner 卸载入口")]
[assembly: AssemblyProduct("VideoCaptioner")]
[assembly: AssemblyCompany("旧日字幕助手")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

static class UninstallLauncher
{
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int MessageBoxW(IntPtr hWnd, string text, string caption, uint type);

    [STAThread]
    private static int Main()
    {
        // Launcher is per-user; every failure is shown in a message box (winexe -> no console).
        try
        {
            string dir = AppDomain.CurrentDomain.BaseDirectory;
            string uninstaller = Path.Combine(dir, "unins000.exe");
            if (!File.Exists(uninstaller))
            {
                MessageBoxW(IntPtr.Zero,
                    "找不到卸载程序 unins000.exe。\r\n\r\n请确认 UNINSTALL.exe 与 unins000.exe 位于同一个安装目录中。\r\n如果目录已被移动或删除，可到「设置 → 应用 → 已安装的应用」中尝试卸载 VideoCaptioner。",
                    "VideoCaptioner 卸载", 0x10);
                return 2;
            }

            string[] args = Environment.GetCommandLineArgs();
            StringBuilder extra = new StringBuilder();
            for (int i = 1; i < args.Length; i++)
            {
                if (extra.Length > 0) extra.Append(' ');
                string a = args[i];
                if (a.Length > 0 && (a.IndexOf(' ') >= 0 || a.IndexOf('\t') >= 0 || a.IndexOf('"') >= 0 || a.IndexOf(';') >= 0 || a.IndexOf(',') >= 0))
                {
                    extra.Append('"').Append(a.Replace("\"", "\\\"")).Append('"');
                }
                else
                {
                    extra.Append(a);
                }
            }

            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = uninstaller;
            psi.Arguments = extra.ToString();
            psi.WorkingDirectory = dir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            Process.Start(psi);

            // Exit immediately: the Inno uninstaller copies itself to %TEMP% and deletes this launcher
            // as part of the uninstall, so do not keep running here.
            return 0;
        }
        catch (Exception ex)
        {
            try
            {
                MessageBoxW(IntPtr.Zero, "无法启动卸载程序：\r\n" + ex.Message, "VideoCaptioner 卸载", 0x10);
            }
            catch (Exception)
            {
            }
            return 1;
        }
    }
}
