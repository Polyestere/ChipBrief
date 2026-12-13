using Microsoft.Win32;
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("ChipBrief · 반도체 뉴스 분석")]
[assembly: AssemblyProduct("ChipBriefDesktop")]

internal class Launcher
{
    [STAThread]
    static void Main()
    {
        const string key = @"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Uninstall\ChipBriefDesktop_is1";
        try
        {
            string folder = Registry.GetValue(key, "InstallLocation", null) as string;
            if (String.IsNullOrEmpty(folder)) throw new FileNotFoundException();
            string app = Path.Combine(folder, "ChipBrief.exe");
            if (!File.Exists(app)) throw new FileNotFoundException();
            Process.Start(new ProcessStartInfo(app) { WorkingDirectory = folder, UseShellExecute = false });
        }
        catch (Exception)
        {
            MessageBox.Show("프로그램을 실행할 수 없습니다. 설치 파일에서 ‘복구 설치’를 선택하세요.",
                "ChipBrief · 반도체 뉴스 분석", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
