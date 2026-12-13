using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace NewsDesktop;

internal interface IEngine : IDisposable
{
    event Action? Disconnected;
    bool IsConnected { get; }
    Task<JsonObject> Request(string method, object? parameters = null, IProgress<string>? progress = null,
        CancellationToken stop = default);
}

internal sealed class PythonEngine : IEngine
{
    readonly Process process;
    readonly SemaphoreSlim gate = new(1, 1);
    readonly object writeLock = new();
    long sequence;
    volatile bool closed;
    public event Action? Disconnected;
    public bool IsConnected => !closed && !process.HasExited;

    public PythonEngine(string root)
    {
        var packaged = App.Packaged;
        var python = packaged ? Path.Combine(root, "NewsWorker.exe") : Path.Combine(root, ".venv", "Scripts", "python.exe");
        if (packaged && !File.Exists(python)) throw new FileNotFoundException("분석 엔진이 없습니다. 설치 파일에서 복구 설치를 선택하세요.");
        if (!File.Exists(python)) throw new FileNotFoundException("Python 환경을 찾지 못했습니다. 프로젝트의 run.cmd를 실행하세요.");
        var info = new ProcessStartInfo(python)
        {
            WorkingDirectory = root,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardInputEncoding = new UTF8Encoding(false),
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };
        if (!packaged)
            foreach (var arg in new[] { "-X", "utf8", "-u", "-m", "desktop.worker" }) info.ArgumentList.Add(arg);
        info.Environment.Remove("PYTHONHOME");
        info.Environment.Remove("PYTHONPATH");
        process = Process.Start(info) ?? throw new IOException("Python을 시작하지 못했습니다.");
        process.Exited += (_, _) => { if (!closed) Disconnected?.Invoke(); };
        process.EnableRaisingEvents = true;
        process.ErrorDataReceived += (_, e) => Debug.WriteLine(e.Data);
        process.BeginErrorReadLine();
    }

    void Send(object frame)
    {
        lock (writeLock)
        {
            if (!IsConnected) throw new IOException("Python 연결이 끊겼습니다. 왼쪽의 ‘다시 연결’을 누르세요.");
            process.StandardInput.WriteLine(JsonSerializer.Serialize(frame));
            process.StandardInput.Flush();
        }
    }

    public async Task<JsonObject> Request(string method, object? parameters = null,
        IProgress<string>? progress = null, CancellationToken stop = default)
    {
        await gate.WaitAsync(stop).ConfigureAwait(false);
        try
        {
            // Anonymous pipes can block on write. Keep both directions off the UI thread.
            var exchange = Task.Run(() => Exchange(method, parameters, progress, stop), stop);
            if (method is not ("hello" or "save" or "restore"))
                return await exchange.ConfigureAwait(false);
            return await exchange.WaitAsync(TimeSpan.FromSeconds(30)).ConfigureAwait(false);
        }
        catch (TimeoutException ex)
        {
            Abort();
            throw new IOException("Python이 30초 동안 응답하지 않았습니다. 다시 연결해 주세요.", ex);
        }
        catch (Exception ex) when (ex is IOException or JsonException or InvalidDataException)
        {
            Abort();
            throw new IOException("Python 연결이 끊겼습니다. 왼쪽의 ‘다시 연결’을 누르세요.", ex);
        }
        finally { gate.Release(); }
    }

    async Task<JsonObject> Exchange(string method, object? parameters,
        IProgress<string>? progress, CancellationToken stop)
    {
        var id = ++sequence;
        stop.ThrowIfCancellationRequested();
        Send(new { id, method, @params = parameters ?? new { } });
        using var cancel = stop.Register(() =>
        {
            try { Send(new { id, method = "cancel" }); }
            catch (IOException) { /* The reader will report disconnection. */ }
        });
        // Drain through the terminal reply, including when cancellation was requested.
        while (await process.StandardOutput.ReadLineAsync().ConfigureAwait(false) is string line)
        {
            if (JsonNode.Parse(line) is not JsonObject frame ||
                frame["id"] is not JsonValue number || !number.TryGetValue<long>(out var replyId) || replyId != id ||
                frame["type"] is not JsonValue kind || !kind.TryGetValue<string>(out var type))
                throw new InvalidDataException("응답 형식 또는 번호가 일치하지 않습니다.");
            var message = frame["message"]?.ToString() ?? "";
            switch (type)
            {
                case "progress": progress?.Report(message); break;
                case "result" when frame["data"] is JsonObject result: return result;
                case "cancelled": throw new OperationCanceledException(message);
                case "error": throw new InvalidOperationException(message);
                default: throw new InvalidDataException("지원되지 않는 응답입니다.");
            }
        }
        throw new EndOfStreamException("Python 프로세스가 종료되었습니다.");
    }

    void Abort()
    {
        try { if (IsConnected) process.Kill(); }
        catch (InvalidOperationException) { /* Already terminated. */ }
    }

    public void Dispose()
    {
        lock (writeLock)
        {
            if (closed) return;
            closed = true;
            try { process.StandardInput.Close(); }
            catch (IOException) { /* Pipe already closed. */ }
        }
        if (!process.WaitForExit(3000)) process.Kill();
        process.Dispose();
    }
}
