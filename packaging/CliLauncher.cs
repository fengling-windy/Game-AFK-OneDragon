using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;

namespace GameAfkOneDragon
{
    internal static class CliLauncher
    {
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern uint GetConsoleProcessList(uint[] processList, uint processCount);

        private static int Main(string[] args)
        {
            try
            {
                Console.OutputEncoding = new UTF8Encoding(false);
            }
            catch
            {
                // Ignore when stdout is redirected or codepage cannot be switched.
            }

            string appDir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
            if (string.IsNullOrEmpty(appDir))
            {
                appDir = AppDomain.CurrentDomain.BaseDirectory;
            }

            string venvPython = Path.Combine(appDir, ".venv", "Scripts", "python.exe");
            string cliScript = Path.Combine(appDir, "afk_core", "cli.py");
            string mainExe = Path.Combine(appDir, "Game-AFK-OneDragon.exe");

            bool noArgs = args == null || args.Length == 0;
            bool standaloneConsole = IsStandaloneConsole();

            string targetFile;
            var launchArgs = new List<string>();

            if (File.Exists(venvPython) && File.Exists(cliScript))
            {
                targetFile = venvPython;
                launchArgs.Add("-m");
                launchArgs.Add("afk_core.cli");
            }
            else if (File.Exists(mainExe))
            {
                targetFile = mainExe;
                launchArgs.Add("--cli");
            }
            else
            {
                Console.Error.WriteLine("[Game-AFK-OneDragon] Neither .venv\\Scripts\\python.exe nor Game-AFK-OneDragon.exe was found.");
                Console.Error.WriteLine("Directory: " + appDir);
                if (standaloneConsole)
                {
                    PauseBeforeExit();
                }
                return 2;
            }

            if (noArgs)
            {
                launchArgs.Add("--help");
            }
            else
            {
                launchArgs.AddRange(args);
            }

            int exitCode = 1;
            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = targetFile,
                    Arguments = JoinArgs(launchArgs),
                    WorkingDirectory = appDir,
                    UseShellExecute = false
                };
                psi.EnvironmentVariables["PYTHONUTF8"] = "1";

                using (var proc = Process.Start(psi))
                {
                    if (proc != null)
                    {
                        proc.WaitForExit();
                        exitCode = proc.ExitCode;
                    }
                }
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine("[Game-AFK-OneDragon] Failed to launch CLI: " + ex.Message);
                exitCode = 1;
            }

            if (noArgs && standaloneConsole)
            {
                PauseBeforeExit();
            }
            return exitCode;
        }

        private static bool IsStandaloneConsole()
        {
            try
            {
                if (Console.IsInputRedirected || Console.IsOutputRedirected)
                {
                    return false;
                }
                var list = new uint[4];
                uint count = GetConsoleProcessList(list, (uint)list.Length);
                return count == 1;
            }
            catch
            {
                return false;
            }
        }

        private static void PauseBeforeExit()
        {
            try
            {
                Console.WriteLine();
                Console.Write("Press any key to exit...");
                Console.ReadKey(true);
            }
            catch
            {
                // Ignore if console input is unavailable.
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
            if (string.IsNullOrEmpty(arg))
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
    }
}
