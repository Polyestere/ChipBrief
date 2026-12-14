using Microsoft.Win32;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace NewsDesktop;

// WPF indexes selected items by hash. A record's hash changes when Picked changes.
internal sealed class Candidate : INotifyPropertyChanged
{
    public required int Id { get; init; }
    public required string Category { get; init; }
    public required string Title { get; init; }
    public required string Published { get; init; }
    public required string Takeaway { get; init; }
    public required string Preview { get; init; }
    public required string Source { get; init; }
    public required string Url { get; init; }
    public event PropertyChangedEventHandler? PropertyChanged;
    bool picked;
    public bool Picked
    {
        get => picked;
        set { picked = value; PropertyChanged?.Invoke(this, new(nameof(Picked))); }
    }
    public override string ToString() => $"{Published}    {Title}    ·    {Source}";
}
internal sealed record Issue(string Label, string Field, string Suggestion, string Evidence, string Action);
internal sealed record Slot(int Index, int Slide, string Title, string Category, string Status, string? Body, string? Published,
    string? Source, string? Author, string? Url, string? Summary, string? Implication, string? KeyPoint, bool CanConfirm,
    Issue[] Issues, string[]? Calculations, string[]? Warnings, bool ShortApproval = false)
{
    public string Meta => $"{Slide}장   ·   {Category}";
    public string Tint => Issues.Length > 0 ? "#FFF1DC" : Url is null ? "#EAF0F7" : "#E1F6EF";
    public string Color => Issues.Length > 0 ? "#974611" : Url is null ? "#516680" : "#087052";
}

public partial class MainWindow : Window
{
    static readonly JsonSerializerOptions Json = new() { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower };
    static readonly Brush Active = new SolidColorBrush(Color.FromRgb(35, 90, 173));
    readonly DispatcherTimer saveDelay = new() { Interval = TimeSpan.FromMilliseconds(500) };
    string root = "";
    IEngine? engine;
    CancellationTokenSource? running;
    JsonObject? defaults, report;
    string[] categories = [], excluded = [];
    Candidate[] rows = [];
    Slot[] slots = [];
    readonly List<int> chosen = [];
    readonly Dictionary<string, ListSortDirection> sorts = new();
    string category = "", batch = "", batchDay = "";
    int page;
    bool restoring, ready, closing, pending, filtering, filling, dirty, connecting;
    Slot? slot;

    public MainWindow()
    {
        InitializeComponent();
        foreach (var path in new[] { OutputPath })
            path.TextChanged += (_, _) => { path.ToolTip = path.Text; if (!path.IsKeyboardFocused) path.CaretIndex = path.Text.Length; };
        Width = Math.Min(Width, SystemParameters.WorkArea.Width - 30);
        Height = Math.Min(Height, SystemParameters.WorkArea.Height - 40);
        saveDelay.Tick += async (_, _) => { saveDelay.Stop(); await SaveSettings(); };
        foreach (var field in new[] { OutputPath, Lower, Upper, Port }) field.TextChanged += Changed;
        foreach (ToggleButton field in new ToggleButton[] { Local, Extract, Spaces, NoSpaces, Duplicates, DeepSearch })
        {
            field.Checked += Changed; field.Unchecked += Changed;
        }
        Model.SelectionChanged += Changed;
        foreach (var editor in new[] { KeyPoint, Summary, Implication, Author })
            editor.TextChanged += (_, _) => { if (!filling) { dirty = true; UpdateCounts(); } };
        Go(0);
    }

    async void Start(object sender, RoutedEventArgs e) => await StartEngine();
    async void Reconnect(object sender, RoutedEventArgs e) => await StartEngine();

    void Offline(IEngine source)
    {
        if (closing || source != engine) return;
        ready = false;
        Connection.Text = "●   Python 연결 끊김";
        ReconnectBtn.Visibility = Visibility.Visible;
        ReconnectBtn.IsEnabled = running == null && !connecting;
        if (report != null) report.Remove("job_id");
        if (batch != "")
        {
            chosen.Clear(); sorts.Clear(); batch = "";
            rows = []; excluded = [];
            ExcludeBtn.Visibility = Visibility.Collapsed;
            ShowRows(category);
            Log("연결이 끊겨 기사 후보가 초기화되었습니다. 다시 연결한 후 검색하세요.");
        }
        else Log("왼쪽의 ‘다시 연결’을 누르세요. 현재 편집 내용은 화면에 유지됩니다.");
    }

    async Task StartEngine()
    {
        if (connecting || closing || running != null) return;
        connecting = true;
        ReconnectBtn.IsEnabled = Pages.IsEnabled = false;
        Connection.Text = "Python 연결 중";
        bool first = defaults == null;
        try
        {
            var dir = new DirectoryInfo(AppContext.BaseDirectory);
            while (!App.Packaged && dir != null && !File.Exists(Path.Combine(dir.FullName, "desktop", "worker.py"))) dir = dir.Parent;
            root = dir?.FullName ?? throw new IOException("프로젝트 폴더에서 실행하세요.");
            engine?.Dispose();
            var current = new PythonEngine(root);
            engine = current;
            current.Disconnected += () => Dispatcher.InvokeAsync(() => Offline(current));
            var data = await current.Request("hello", progress: new Progress<string>(Log));
            if (closing) return;
            if (data["protocol"]!.GetValue<int>() != 1) throw new IOException("Python 연결 버전을 확인하세요.");
            var today = DateTime.Parse(data["today"]!.ToString());
            Days.Text = $"최근 3일    {today.AddDays(-2):yyyy.MM.dd}   –   {today:yyyy.MM.dd}";
            if (first)
            {
                Model.ItemsSource = data["models"]!.Deserialize<string[]>();
                categories = data["categories"]!.Deserialize<string[]>()!;
                ApplySettings(data["settings"]!.AsObject());
                Categories.Children.Clear();
                foreach (var name in categories)
                {
                    var tab = new Button { Tag = name };
                    tab.Click += (_, _) => ShowRows(name);
                    Categories.Children.Add(tab);
                }
                ShowRows(categories[0]);
                defaults = data["defaults"]!.AsObject();
                Saved.Text = "변경한 설정은 자동 저장됩니다.";
                Status.Text = "저장 폴더를 확인하고 기사 후보를 검색하세요.";
            }
            else
            {
                Log("Python에 다시 연결했습니다. 중단된 요청은 자동으로 반복하지 않습니다.");
                if (report != null)
                {
                    try
                    {
                        var restored = await current.Request("restore", new
                        {
                            path = report["path"]!.ToString(),
                            digest = report["digest"]!.ToString()
                        });
                        report["job_id"] = restored["job_id"]!.ToString();
                        Log("기존 작업에 다시 연결했습니다. 저장 중 끊겼다면 결과 폴더에서 최신 버전을 확인하세요.");
                    }
                    catch (InvalidOperationException ex)
                    {
                        Log($"작업을 복원할 수 없습니다. {ex.Message} 편집 내용을 복사한 뒤 작업 파일을 다시 여세요.");
                    }
                }
            }
            if (closing) return;
            if (!current.IsConnected) throw new IOException("Python이 종료되었습니다. 다시 연결해 주세요.");
            Connection.Text = "●   Python 연결됨";
            ReconnectBtn.Visibility = Visibility.Collapsed;
            Pages.IsEnabled = ready = true;
            if (pending) saveDelay.Start();
        }
        catch (Exception err)
        {
            ready = false;
            engine?.Dispose(); engine = null;
            if (closing) return;
            Connection.Text = "연결 실패";
            ReconnectBtn.Visibility = Visibility.Visible;
            Pages.IsEnabled = defaults != null;
            Error(err);
        }
        finally { connecting = false; ReconnectBtn.IsEnabled = true; }
        if (first && ready && Environment.GetCommandLineArgs() is [_, string file] && file.EndsWith(".job.json") && File.Exists(file))
            await LoadReport(file, false);
    }

    void Changed(object sender, RoutedEventArgs e)
    {
        if (defaults == null || restoring) return;
        if (ready && (sender == Model || sender == Port)) Connection.Text = "●   Python 연결됨";
        pending = true;
        Saved.Text = ready ? "설정 변경 중" : "다시 연결하면 설정이 저장됩니다.";
        saveDelay.Stop(); saveDelay.Start();
    }

    void ApplySettings(JsonObject data)
    {
        restoring = true;
        OutputPath.Text = data["output_dir"]!.ToString();
        Lower.Text = data["tolerance_lower"]!.ToString(); Upper.Text = data["tolerance_upper"]!.ToString();
        Port.Text = data["local_port"]!.ToString(); Model.SelectedItem = data["local_model"]!.ToString();
        Spaces.IsChecked = data["include_spaces"]!.GetValue<bool>();
        NoSpaces.IsChecked = !Spaces.IsChecked;
        Local.IsChecked = data["summary_mode"]!.ToString() == "local";
        Extract.IsChecked = !Local.IsChecked;
        Duplicates.IsChecked = data["semantic_duplicates"]!.GetValue<bool>();
        DeepSearch.IsChecked = data["deep_search"]!.GetValue<bool>();
        restoring = false;
    }

    object Settings()
    {
        if (!int.TryParse(Port.Text, out var port) || port is < 1 or > 65535)
            throw new InvalidOperationException("포트는 1~65535의 숫자로 입력하세요.");
        if (!int.TryParse(Lower.Text, out var lo) || !int.TryParse(Upper.Text, out var hi)
            || lo is < 0 or > 100 || hi is < 0 or > 100)
            throw new InvalidOperationException("글자 수 허용 범위는 각각 0~100입니다.");
        return new
        {
            output_dir = OutputPath.Text.Trim(),
            summary_mode = Local.IsChecked == true ? "local" : "extract",
            include_spaces = Spaces.IsChecked == true,
            tolerance_lower = lo,
            tolerance_upper = hi,
            local_model = Model.SelectedItem,
            local_port = port,
            semantic_duplicates = Duplicates.IsChecked == true,
            deep_search = DeepSearch.IsChecked == true
        };
    }

    async Task SaveSettings()
    {
        if (!ready || !pending || running != null || engine == null) return;
        try
        {
            var settings = Settings();
            pending = false;
            await engine.Request("save", new { settings });
            if (!pending) Saved.Text = "설정 저장 완료";
        }
        catch (Exception ex) { pending = true; Saved.Text = ex.Message; }
    }

    void Log(string message)
    {
        Status.Text = message;
        Logs.AppendText(message + Environment.NewLine);
        Logs.ScrollToEnd();
    }
    void Error(Exception ex)
    {
        Log(ex.Message);
        if (!closing) MessageBox.Show(this, ex.Message, "작업 확인", MessageBoxButton.OK, MessageBoxImage.Warning);
    }
    bool Ask(string text) => MessageBox.Show(this, text, "확인", MessageBoxButton.YesNo, MessageBoxImage.Question) == MessageBoxResult.Yes;

    async Task Run(string method, object args, Action<JsonObject> done)
    {
        if (running != null) return;
        if (!ready || engine == null) { Log("왼쪽의 ‘다시 연결’을 먼저 누르세요."); return; }
        if (report != null && report["job_id"] == null && method is ("edit" or "retry" or "confirm" or "alternatives" or "replace" or "suggest"))
        {
            Log("작업 파일이 변경되었거나 없습니다. 편집 내용을 복사한 뒤 기존 작업을 다시 여세요.");
            return;
        }
        saveDelay.Stop();
        running = new CancellationTokenSource();
        Pages.IsEnabled = false; CancelBtn.IsEnabled = true;
        Progress.Visibility = Visibility.Visible; Progress.IsIndeterminate = true;
        Log("작업을 시작합니다.");
        try
        {
            var data = JsonSerializer.SerializeToNode(args)!.AsObject();
            var settings = Settings();
            if (pending)
            {
                await engine.Request("save", new { settings });
                pending = false;
                Saved.Text = "설정 저장 완료";
            }
            data["settings"] = JsonSerializer.SerializeToNode(settings);
            if (report?["job_id"] is JsonNode jobId) data["job_id"] = jobId.ToString();
            var reply = await engine.Request(method, data, new Progress<string>(Log), running.Token);
            Log("작업 완료");
            done(reply);
        }
        catch (OperationCanceledException) { Log("작업을 취소했습니다."); }
        catch (Exception err) { Error(err); }
        finally
        {
            running.Dispose(); running = null; Pages.IsEnabled = ReconnectBtn.IsEnabled = true; CancelBtn.IsEnabled = false;
            Progress.IsIndeterminate = false; Progress.Visibility = Visibility.Collapsed;
            if (closing) Close();
        }
    }
    void CancelWork(object sender, RoutedEventArgs e)
    {
        CancelBtn.IsEnabled = false;
        running?.Cancel();
        Log("취소 요청을 보냈습니다. 진행 중인 요청이 끝나면 멈춥니다.");
    }
    void LogClick(object sender, RoutedEventArgs e) => Logs.Visibility = Logs.IsVisible ? Visibility.Collapsed : Visibility.Visible;
    void ClosingWindow(object? sender, CancelEventArgs e)
    {
        if (running != null)
        {
            e.Cancel = true;
            if (!closing && Ask("진행 중인 작업을 취소하고 종료할까요?")) { closing = true; running.Cancel(); }
            return;
        }
        if (!closing && !Discard()) { e.Cancel = true; return; }
        closing = true; saveDelay.Stop();
        if (pending)
        {
            try
            {
                if (!ready || engine == null) throw new IOException("연결이 끊겨 설정을 저장할 수 없습니다.");
                engine.Request("save", new { settings = Settings() }).GetAwaiter().GetResult();
            }
            catch (Exception err) { if (!Ask(err.Message + "\n설정을 저장하지 않고 닫을까요?")) { e.Cancel = true; closing = false; return; } }
        }
        engine?.Dispose();
    }

    void Navigate(object sender, RoutedEventArgs e) => Go(int.Parse(((Button)sender).Tag.ToString()!));
    void Go(int index)
    {
        page = index;
        var buttons = new[] { NavSettings, NavSelect, NavReview };
        var panels = new[] { Setup, SelectPage, Review };
        for (int i = 0; i < 3; i++)
        {
            buttons[i].Background = i == page ? Active : Brushes.Transparent;
            panels[i].Visibility = i == page ? Visibility.Visible : Visibility.Collapsed;
        }
    }
    void Reset(object s, RoutedEventArgs e)
    {
        if (!Ask("설정을 기본값으로 되돌릴까요?")) return;
        ApplySettings(defaults!); Changed(Model, e);
    }
    void PickFolder(object s, RoutedEventArgs e)
    {
        var d = new OpenFolderDialog();
        if (d.ShowDialog(this) == true) OutputPath.Text = d.FolderName;
    }
    void Open(string path)
    {
        try { Process.Start(new ProcessStartInfo(path) { UseShellExecute = true }); }
        catch (Exception ex) { Error(ex); }
    }
    void Manual(object s, RoutedEventArgs e) => Open(Path.Combine(root, App.Packaged ? "_internal" : "", "news_report", "manual", "index.html"));
    void SourceClick(object s, RoutedEventArgs e)
    {
        var url = page == 1 ? (Table.SelectedItem as Candidate)?.Url : slot?.Url;
        if (url?.StartsWith("https://example.org/demo/") == true) { Log("시연용으로 작성한 가상 기사입니다."); return; }
        if (Uri.TryCreate(url, UriKind.Absolute, out var uri) && uri.Scheme is "http" or "https") Open(uri.AbsoluteUri);
    }
    async void Connect(object s, RoutedEventArgs e)
    {
        if (!ready) { Log("왼쪽의 ‘다시 연결’을 먼저 누르세요."); return; }
        Connection.Text = "로컬 AI 확인 중";
        await Run("connect", new { }, r => { Connection.Text = "●   로컬 AI 연결됨"; Log(r["message"]!.ToString()); });
        if (Connection.Text == "로컬 AI 확인 중") Connection.Text = "로컬 AI 확인 필요";
    }
    async void Diagnose(object s, RoutedEventArgs e) => await Run("diagnose", new { }, r => MessageBox.Show(this, r["message"]!.ToString(), "PC 환경 점검"));

    async void Search(object s, RoutedEventArgs e)
    {
        if (chosen.Count > 0 && !Ask("다시 검색하면 선택 목록이 초기화됩니다. 계속할까요?")) return;
        await Run(s == DemoBtn ? "demo" : "search", new { }, r =>
        {
            batch = r["batch_id"]!.ToString(); batchDay = r["run_date"]!.ToString();
            rows = r["rows"]!.Deserialize<Candidate[]>(Json)!;
            excluded = r["excluded"]!.Deserialize<string[]>()!;
            ExcludeBtn.Visibility = excluded.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
            chosen.Clear(); sorts.Clear();
            ShowRows(categories.FirstOrDefault(c => rows.Any(a => a.Category == c)) ?? categories[0]);
            Go(1);
            Log(rows.Length == 0 ? "조건에 맞는 후보가 없습니다." : $"{batchDay} 기준 후보 {rows.Length}건을 찾았습니다.");
            foreach (var warning in r["warnings"]!.AsArray()) Log(warning!.ToString());
        });
    }

    void ShowRows(string name)
    {
        category = name;
        var view = rows.Where(a => a.Category == name);
        foreach (var col in Table.Columns) col.SortDirection = null;
        if (sorts.TryGetValue(category, out var dir))
        {
            view = dir == ListSortDirection.Descending ? view.OrderByDescending(a => a.Published) : view.OrderBy(a => a.Published);
            Table.Columns[1].SortDirection = dir;
        }
        Table.ItemsSource = view.ToList();
        Table.SelectedIndex = Table.Items.Count > 0 ? 0 : -1;
        UpdatePicked();
    }
    void UpdatePicked()
    {
        foreach (Button tab in Categories.Children)
        {
            string name = (string)tab.Tag;
            tab.Content = $"{name}   {chosen.Count(i => rows[i].Category == name)} / {rows.Count(a => a.Category == name)}";
            tab.Background = name == category ? Active : Brushes.White;
            tab.Foreground = name == category ? Brushes.White : Brushes.SlateGray;
        }
        Chosen.Text = $"선택 {chosen.Count} / 8건";
        CreateBtn.IsEnabled = chosen.Count is >= 1 and <= 8;
        Hint.Text = batch == "" ? "설정에서 기사 후보 검색을 시작하세요." : rows.Length == 0 ? "다른 날짜에 다시 검색해 주세요." :
            chosen.Count == 0 ? $"{batchDay}   ·   선택 칸을 클릭하거나 제목을 두 번 누르세요." :
            chosen.Count < 8 ? $"선택 기사 {chosen.Count}건을 작성하고 마지막 {8 - chosen.Count}장은 비웁니다." : "8장을 모두 작성합니다.";
    }
    void Sort(object sender, DataGridSortingEventArgs e)
    {
        if (e.Column.SortMemberPath != "Published") return;
        e.Handled = true;
        var current = Table.SelectedItem;
        sorts[category] = e.Column.SortDirection == ListSortDirection.Descending ? ListSortDirection.Ascending : ListSortDirection.Descending;
        ShowRows(category);
        if (current != null) { Table.SelectedItem = current; Table.ScrollIntoView(current); }
    }
    void PreviewRow(object s, SelectionChangedEventArgs e)
    {
        var row = Table.SelectedItem as Candidate;
        TitlePreview.Text = row?.Title ?? "선택한 기사가 없습니다.";
        MessagePreview.Text = row?.Takeaway ?? "";
        BodyPreview.Text = row?.Preview ?? "";
        PreviewScroll.ScrollToHome();
    }
    void Toggle(Candidate row)
    {
        if ((uint)row.Id >= rows.Length || rows[row.Id] != row || row.Category != category) return;
        if (!chosen.Remove(row.Id))
        {
            if (chosen.Count >= 8) Log("최대 8건까지 선택할 수 있습니다. 먼저 다른 기사를 해제하세요.");
            else chosen.Add(row.Id);
        }
        row.Picked = chosen.Contains(row.Id);
        UpdatePicked();
        if (Table.SelectedItem != row) Table.SelectedItem = row;
    }
    void Pick(object s, RoutedEventArgs e)
    {
        var box = (CheckBox)s;
        if (box.DataContext is not Candidate row || box.IsChecked == row.Picked) return;
        Toggle(row);
        box.SetCurrentValue(ToggleButton.IsCheckedProperty, row.Picked);
    }
    void DoublePick(object s, MouseButtonEventArgs e)
    {
        var element = e.OriginalSource as DependencyObject;
        while (element is Visual && element is not DataGridCell) element = VisualTreeHelper.GetParent(element);
        if (element is DataGridCell cell && cell.Column != Table.Columns[0] && cell.DataContext is Candidate row) Toggle(row);
    }
    void PickKey(object s, KeyEventArgs e)
    {
        if (e.Key == Key.Space && Table.SelectedItem is Candidate row) { e.Handled = true; if (!e.IsRepeat) Toggle(row); }
    }
    void Excluded(object s, RoutedEventArgs e)
    {
        var text = new TextBox
        {
            Text = string.Join("\n\n", excluded),
            IsReadOnly = true,
            TextWrapping = TextWrapping.Wrap,
            VerticalContentAlignment = VerticalAlignment.Top,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto
        };
        new Window
        {
            Owner = this,
            Title = "중복 제외 기사 → 대표 기사",
            Width = 760,
            Height = 520,
            WindowStartupLocation = WindowStartupLocation.CenterOwner,
            Content = text
        }.ShowDialog();
    }
    async void Generate(object s, RoutedEventArgs e)
    {
        if (chosen.Count == 0 || !Discard()) return;
        await Run("generate", new { batch_id = batch, indices = chosen.ToArray() }, r => Display(r));
    }

    async void OpenJob(object s, RoutedEventArgs e) => await PickJob(false);
    async void ResumeJob(object s, RoutedEventArgs e) => await PickJob(true);
    async Task PickJob(bool resume)
    {
        var dir = OutputPath.Text;
        if (resume) dir = Path.Combine(dir, ".progress");
        else if (report != null) dir = Path.GetDirectoryName(report["path"]!.ToString())!;
        var d = new OpenFileDialog { InitialDirectory = dir, Filter = "뉴스 보고서 작업|*.job.json", Title = resume ? "중단된 작업 이어서 작성" : "기존 작업 열기" };
        if (d.ShowDialog(this) == true && Discard()) await LoadReport(d.FileName, resume);
    }
    Task LoadReport(string path, bool resume) => Run(resume ? "resume" : "open", new { path }, r => Display(r));

    void Display(JsonObject data, int index = -1)
    {
        slots = data["slots"]!.Deserialize<Slot[]>(Json)!;
        report = data; dirty = false;
        var count = slots.Count(a => a.Issues.Length != 0);
        JobInfo.Text = $"{data["run_date"]}    ·    기사 {slots.Count(a => a.Url != null)}건    ·    검토 필요 {count}건    ·    버전 {data["version"]}";
        OnlyBtn.Content = $"검토 필요  {count}"; OnlyBtn.IsEnabled = count > 0;
        filtering = filtering && count > 0 && index >= 0;
        ShowSlots(index < 0 ? slots.FirstOrDefault(a => a.Issues.Length != 0)?.Index ?? 0 : index);
        Go(2);
        foreach (var warning in data["warnings"]!.AsArray()) Log(warning!.ToString());
        Log(data["report"]!.ToString());
    }
    void ShowSlots(int index)
    {
        var list = slots.Where(a => !filtering || a.Issues.Length > 0).ToList();
        slot = null;
        Slots.ItemsSource = list;
        Slots.SelectedItem = list.FirstOrDefault(a => a.Index == index) ?? list.FirstOrDefault();
        if (Slots.SelectedItem != null) Slots.ScrollIntoView(Slots.SelectedItem);
    }
    void AllSlots(object s, RoutedEventArgs e) { if (Discard()) { filtering = false; ShowSlots(slot?.Index ?? 0); } }
    void Flagged(object s, RoutedEventArgs e) { if (Discard()) { filtering = true; ShowSlots(slot?.Index ?? 0); } }
    bool Discard() => !dirty || Ask("저장하지 않은 수정 내용이 있습니다. 저장하지 않고 계속할까요?");
    void SlotChanged(object s, SelectionChangedEventArgs e)
    {
        if (filling || Slots.SelectedItem is not Slot current) return;
        if (slot != null && !Discard()) { filling = true; Slots.SelectedItem = slot; filling = false; return; }
        slot = current; filling = true;
        Details.Visibility = Visibility.Visible;
        ArticleInfo.Text = $"{slot.Meta}   ·   {slot.Status}   {slot.Published}   {slot.Source}";
        ArticleTitle.Text = slot.Title;
        bool filled = slot.Url != null;
        ReplaceBtn.Content = filled ? "기사 교체" : "빈 슬롯 채우기";
        ArticleContent.Visibility = filled ? Visibility.Visible : Visibility.Collapsed;
        RetryBtn.IsEnabled = DraftBtn.IsEnabled = SaveBtn.IsEnabled = OpenSource.IsEnabled = filled;
        Original.Text = slot.Body ?? "";
        Author.Text = slot.Author ?? "";
        KeyPoint.Text = slot.KeyPoint ?? ""; Summary.Text = slot.Summary ?? ""; Implication.Text = slot.Implication ?? "";
        Alert.Visibility = slot.Issues.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        Issues.ItemsSource = slot.Issues;
        Issues.SelectedIndex = slot.Issues.Length > 0 ? 0 : -1;
        KeepBtn.Content = slot.ShortApproval ? "현재 분량으로 승인" : "기존 내용 유지";
        Calculations.Text = string.Join("\n", (slot.Calculations ?? []).Concat(slot.Warnings ?? []));
        DetailScroll.ScrollToHome();
        dirty = false; filling = false; UpdateCounts();
    }
    void UpdateCounts()
    {
        if (report == null) return;
        var settings = report["settings"]!;
        bool spaces = settings["include_spaces"]!.GetValue<bool>();
        int lo = settings["tolerance_lower"]!.GetValue<int>(), hi = settings["tolerance_upper"]!.GetValue<int>();
        int Count(string s) => s.EnumerateRunes().Count(c => spaces || !Rune.IsWhiteSpace(c));
        KeyCount.Text = $"핵심포인트   {KeyPoint.Text.EnumerateRunes().Count()} / 45자";
        SummaryCount.Text = $"기사 요약   {Count(Summary.Text)}자    ·    {300 - lo}~{300 + hi}자";
        ImplicationCount.Text = $"시사점   {Count(Implication.Text)}자    ·    {200 - lo}~{200 + hi}자";
        KeepBtn.IsEnabled = !dirty && slot?.CanConfirm == true;
        SaveBtn.Content = !dirty ? "수정 후 저장" : Shortfall().Length > 0 ? "현재 분량 승인 후 저장" : "수정 내용 저장";
        SaveBtn.IsEnabled = dirty;
    }
    string Shortfall()
    {
        if (report == null || string.IsNullOrWhiteSpace(Summary.Text) ||
            string.IsNullOrWhiteSpace(Implication.Text) || string.IsNullOrWhiteSpace(KeyPoint.Text) ||
            KeyPoint.Text.Trim().EnumerateRunes().Count() > 45 || KeyPoint.Text.Trim().IndexOfAny(['\r', '\n']) >= 0)
            return "";
        var settings = report["settings"]!;
        bool spaces = settings["include_spaces"]!.GetValue<bool>();
        int lo = settings["tolerance_lower"]!.GetValue<int>(), hi = settings["tolerance_upper"]!.GetValue<int>();
        var lines = new List<string>();
        foreach (var (label, text, target) in new[] { ("기사 요약", Summary.Text, 300), ("시사점", Implication.Text, 200) })
        {
            int n = text.Trim().Replace("\r\n", "\n").EnumerateRunes().Count(c => spaces || !Rune.IsWhiteSpace(c));
            if (n > target + hi) return "";
            if (n < target - lo) lines.Add($"{label} {n}자 · {target - lo - n}자 부족");
        }
        return string.Join("\n", lines);
    }
    bool ApproveLength() => Ask(Shortfall() + "\n\n현재 분량으로 승인하고 새 버전을 저장할까요?\n원문 수치 등 다른 검토 사유가 있으면 승인이 보류됩니다.");
    void IssueChanged(object s, SelectionChangedEventArgs e)
    {
        if (Issues.SelectedItem is not Issue issue) return;
        Evidence.Text = issue.Evidence;
        Suggestion.Text = issue.Suggestion.Length > 0 ? "추천 수정안   " + issue.Suggestion : "";
        SuggestBtn.IsEnabled = issue.Field.Length > 0;
        SuggestBtn.Content = issue.Suggestion.Length > 0 ? "수정안 불러오기" :
            issue.Action == "분량 보완" ? "AI 분량 보완" : "AI 수정안 요청";
    }
    async void Suggest(object s, RoutedEventArgs e)
    {
        if (slot == null || Issues.SelectedItem is not Issue issue) return;
        var target = issue.Field switch { "summary" => Summary, "implication" => Implication, _ => KeyPoint };
        var saved = issue.Field switch { "summary" => slot.Summary, "implication" => slot.Implication, _ => slot.KeyPoint };
        if (target.Text != saved && !Ask("이 항목의 편집 내용을 수정안으로 덮어쓸까요?")) return;
        await Run("suggest", new { index = slot.Index, issue = Issues.SelectedIndex }, r =>
        {
            target.Text = r["text"]!.ToString();
            Dispatcher.BeginInvoke(() => { target.Focus(); target.BringIntoView(); });
            Log("수정안을 확인한 뒤 수정 내용 저장을 누르세요.");
        });
    }
    void OpenReport(object s, RoutedEventArgs e)
    {
        var path = report?["report"]?.ToString();
        if (File.Exists(path) && Path.GetExtension(path).Equals(".pptx", StringComparison.OrdinalIgnoreCase)) Open(path);
        else Log("해당 PPTX 파일을 찾을 수 없습니다.");
    }
    void Contents(object s, RoutedEventArgs e)
    {
        if (slots.Length == 0) return;
        var list = new ListBox { Margin = new Thickness(16), FontSize = 15 };
        foreach (var item in slots) list.Items.Add(new ListBoxItem { Content = $"{item.Meta}     {item.Title}", Padding = new Thickness(6, 10, 6, 10) });
        var popup = new Window { Title = "목차 미리보기", Owner = this, Width = 840, Height = 475, Content = list, WindowStartupLocation = WindowStartupLocation.CenterOwner };
        list.SelectionChanged += (_, _) => { if (list.SelectedIndex >= 0) { popup.Close(); if (Discard()) { filtering = false; ShowSlots(list.SelectedIndex); } } };
        popup.ShowDialog();
    }
    Task Modify(string command, object param)
    {
        int index = slot!.Index;
        return Run(command, param, r => Display(r, index));
    }
    async void Keep(object s, RoutedEventArgs e)
    {
        if (!dirty && slot != null && (slot.ShortApproval ? ApproveLength() : Ask("원문을 확인하셨나요? 현재 내용으로 검토를 완료합니다.")))
            await Modify("confirm", new { index = slot.Index });
    }
    async void Retry(object s, RoutedEventArgs e)
    {
        if (slot != null && Discard()) await Modify("retry", new { index = slot.Index });
    }
    async void Draft(object s, RoutedEventArgs e) => await SaveChanges(true);
    async void SaveEdit(object s, RoutedEventArgs e)
    {
        bool approveShort = Shortfall().Length > 0;
        if (!approveShort || ApproveLength()) await SaveChanges(false, approveShort);
    }
    Task SaveChanges(bool draft, bool approveShort = false) => Modify("edit", new
    {
        index = slot!.Index,
        draft,
        approve_short = approveShort,
        author = Author.Text,
        values = new { summary = Summary.Text, implication = Implication.Text, key_point = KeyPoint.Text }
    });

    async void Replace(object s, RoutedEventArgs e)
    {
        if (slot == null || !Discard()) return;
        int index = slot.Index;
        var popup = new Window
        {
            Title = $"{slot.Slide}장에 넣을 분야를 선택하세요",
            Owner = this,
            Width = 490,
            Height = 155,
            ResizeMode = ResizeMode.NoResize,
            WindowStartupLocation = WindowStartupLocation.CenterOwner
        };
        var fields = new UniformGrid { Rows = 1, Margin = new Thickness(16, 22, 16, 22) };
        popup.Content = fields;
        string? selected = null;
        foreach (var name in categories)
        {
            var btn = new Button { Content = name };
            btn.Click += (_, _) => { selected = name; popup.DialogResult = true; };
            fields.Children.Add(btn);
        }
        if (popup.ShowDialog() != true) return;
        JsonObject? result = null;
        await Run("alternatives", new { index, category = selected }, r => result = r);
        if (result == null || closing) return;
        var suggestions = result["rows"]!.Deserialize<Candidate[]>(Json)!;
        if (suggestions.Length == 0) { Log("중복을 제외한 대체 후보가 없습니다."); return; }
        var panel = new DockPanel { Margin = new Thickness(16) };
        var dialog = new Window { Title = "대체 기사 선택", Owner = this, Content = panel, Width = 840, Height = 570, WindowStartupLocation = WindowStartupLocation.CenterOwner };
        var use = new Button { Content = "이 기사로 교체하고 저장", Style = (Style)FindResource("Primary") };
        use.Click += (_, _) => dialog.DialogResult = true;
        DockPanel.SetDock(use, Dock.Bottom); panel.Children.Add(use);
        var list = new ListBox { ItemsSource = suggestions, Height = 235, FontSize = 14 };
        var preview = new TextBox
        {
            IsReadOnly = true,
            TextWrapping = TextWrapping.Wrap,
            VerticalContentAlignment = VerticalAlignment.Top,
            Margin = new Thickness(0, 12, 0, 12),
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto
        };
        DockPanel.SetDock(list, Dock.Top); panel.Children.Add(list); panel.Children.Add(preview);
        list.SelectionChanged += (_, _) => { if (list.SelectedItem is Candidate c) preview.Text = c.Takeaway + "\n\n" + c.Preview; };
        list.SelectedIndex = 0;
        if (dialog.ShowDialog() == true && list.SelectedItem is Candidate candidate)
            await Modify("replace", new { index, token = result["token"]!.ToString(), choice = candidate.Id });
    }
}
