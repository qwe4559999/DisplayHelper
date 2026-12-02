using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;

[assembly: AssemblyTitle("Display Helper")]
[assembly: AssemblyDescription("Display Calibration and Helper Utility")]
[assembly: AssemblyProduct("Display Helper")]
[assembly: AssemblyCompany("DisplayHelper")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

namespace DisplayHelperStub
{
    internal static class Program
    {
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern int MessageBoxW(IntPtr hWnd, string text, string caption, uint type);

        private const uint MB_OK = 0x00000000;
        private const uint MB_ICONERROR = 0x00000010;

        [STAThread]
        private static int Main(string[] args)
        {
            string baseDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\', '/');
            string launcherPy = Path.Combine(baseDir, "launcher.py");
            if (!File.Exists(launcherPy))
            {
                MessageBoxW(
                    IntPtr.Zero,
                    "launcher.py was not found in:\n" + baseDir + "\n\nPlease re-extract the package.",
                    "Display Helper",
                    MB_OK | MB_ICONERROR
                );
                return 1;
            }

            string[] candidates = new[]
            {
                Path.Combine(baseDir, "runtime", "pythonw.exe"),
                Path.Combine(baseDir, ".venv", "Scripts", "pythonw.exe"),
                Path.Combine(baseDir, "runtime", "python.exe"),
                Path.Combine(baseDir, ".venv", "Scripts", "python.exe")
            };

            string pythonExe = null;
            foreach (string c in candidates)
            {
                if (File.Exists(c))
                {
                    pythonExe = c;
                    break;
                }
            }

            if (pythonExe == null)
            {
                MessageBoxW(
                    IntPtr.Zero,
                    "Python runtime not found.\n\n" +
                    "- Portable package: ensure the runtime\\ folder is intact.\n" +
                    "- Source checkout: run the installer inside tools\\ first.",
                    "Display Helper",
                    MB_OK | MB_ICONERROR
                );
                return 1;
            }

            string forwarded = args != null && args.Length > 0
                ? BuildArgString(args)
                : "--start";

            var psi = new ProcessStartInfo
            {
                FileName = pythonExe,
                Arguments = "-OO \"" + launcherPy + "\" " + forwarded,
                WorkingDirectory = baseDir,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            psi.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";

            try
            {
                Process.Start(psi);
                return 0;
            }
            catch (Exception ex)
            {
                MessageBoxW(
                    IntPtr.Zero,
                    "Failed to launch Display Helper:\n" + ex.Message,
                    "Display Helper",
                    MB_OK | MB_ICONERROR
                );
                return 1;
            }
        }

        private static string BuildArgString(string[] args)
        {
            var parts = new string[args.Length];
            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i] ?? string.Empty;
                if (a.Length == 0 || a.IndexOfAny(new[] { ' ', '\t', '"' }) >= 0)
                {
                    parts[i] = "\"" + a.Replace("\"", "\\\"") + "\"";
                }
                else
                {
                    parts[i] = a;
                }
            }
            return string.Join(" ", parts);
        }
    }
}
