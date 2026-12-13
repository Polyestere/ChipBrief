using System.Runtime.InteropServices;
using System.Windows;

namespace NewsDesktop;
public partial class App : Application
{
    internal static bool Packaged => typeof(App).Assembly.GetName().Name == "ChipBrief";
    Mutex? instance;

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern IntPtr FindWindow(string? className, string title);
    [DllImport("user32.dll")]
    static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")]
    static extern bool ShowWindow(IntPtr window, int command);

    protected override void OnStartup(StartupEventArgs e)
    {
        if (Packaged)
        {
            instance = new Mutex(false, "ChipBriefDesktopRunning", out var first);
            if (!first)
            {
                var window = FindWindow(null, "ChipBrief · 반도체 뉴스 분석");
                if (window != IntPtr.Zero) { ShowWindow(window, 9); SetForegroundWindow(window); }
                Shutdown();
                return;
            }
        }
        base.OnStartup(e);
    }

    protected override void OnExit(ExitEventArgs e)
    {
        instance?.Dispose();
        base.OnExit(e);
    }
}
