using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;

namespace GameAfkOneDragon
{
    internal static class AdminLauncher
    {
        private const uint MB_OK = 0x00000000;
        private const uint MB_ICONERROR = 0x00000010;

        [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern int MessageBoxW(IntPtr hWnd, string text, string caption, uint type);

        [STAThread]
        private static int Main(string[] args)
        {
            string appDir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
            if (string.IsNullOrEmpty(appDir))
            {
                appDir = AppDomain.CurrentDomain.BaseDirectory;
            }

            string mainExe = Path.Combine(appDir, "Game-AFK-OneDragon.exe");
            string guiScript = Path.Combine(appDir, "gui", "main.py");
            string venvPythonW = Path.Combine(appDir, ".venv", "Scripts", "pythonw.exe");
            string venvPython = Path.Combine(appDir, ".venv", "Scripts", "python.exe");

            string targetFile = null;
            var launchArgs = new List<string>();
            bool createNoWindow = false;

            if (File.Exists(mainExe))
            {
                targetFile = mainExe;
                if (args != null && args.Length > 0)
                {
                    launchArgs.AddRange(args);
                }
            }
            else if (File.Exists(guiScript))
            {
                if (File.Exists(venvPythonW))
                {
                    targetFile = venvPythonW;
                }
                else if (File.Exists(venvPython))
                {
                    targetFile = venvPython;
                }
                else
                {
                    targetFile = "pythonw.exe";
                }
                createNoWindow = true;
                launchArgs.Add(guiScript);
                if (args != null && args.Length > 0)
                {
                    launchArgs.AddRange(args);
                }
            }
            else
            {
                ShowError(
                    "未找到主程序 Game-AFK-OneDragon.exe 或源码入口 gui\\main.py。\n\n" +
                    "请确保 Game-AFK-OneDragon-Admin.exe 位于 Game-AFK-OneDragon 安装/解压目录中。\n" +
                    "当前目录：" + appDir
                );
                return 2;
            }

            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = targetFile,
                    Arguments = JoinArgs(launchArgs),
                    WorkingDirectory = appDir,
                    UseShellExecute = false,
                    CreateNoWindow = createNoWindow
                };

                Process.Start(psi);
                return 0;
            }
            catch (Exception ex)
            {
                ShowError(
                    "以管理员身份启动 Game-AFK-OneDragon 失败：\n\n" +
                    targetFile + "\n" +
                    ex.Message
                );
                return 1;
            }
        }

        private static string JoinArgs(IList<string> args)
        {
            if (args == null || args.Count == 0)
            {
                return string.Empty;
            }

            var sb = new StringBuilder();
            for (int i = 0; i < args.Count; i++)
            {
                if (i > 0)
                {
                    sb.Append(' ');
                }
                sb.Append(QuoteArg(args[i]));
            }
            return sb.ToString();
        }

        private static string QuoteArg(string arg)
        {
            if (arg == null)
            {
                return "\"\"";
            }
            if (arg.Length == 0)
            {
                return "\"\"";
            }

            bool needsQuotes = false;
            for (int i = 0; i < arg.Length; i++)
            {
                char c = arg[i];
                if (char.IsWhiteSpace(c) || c == '"')
                {
                    needsQuotes = true;
                    break;
                }
            }
            if (!needsQuotes)
            {
                return arg;
            }

            var sb = new StringBuilder();
            sb.Append('"');
            int backslashes = 0;
            for (int i = 0; i < arg.Length; i++)
            {
                char c = arg[i];
                if (c == '\\')
                {
                    backslashes++;
                }
                else if (c == '"')
                {
                    sb.Append('\\', backslashes * 2 + 1);
                    sb.Append('"');
                    backslashes = 0;
                }
                else
                {
                    if (backslashes > 0)
                    {
                        sb.Append('\\', backslashes);
                        backslashes = 0;
                    }
                    sb.Append(c);
                }
            }
            if (backslashes > 0)
            {
                sb.Append('\\', backslashes * 2);
            }
            sb.Append('"');
            return sb.ToString();
        }

        private static void ShowError(string message)
        {
            MessageBoxW(IntPtr.Zero, message, "Game-AFK-OneDragon (Admin)", MB_OK | MB_ICONERROR);
        }
    }
}
