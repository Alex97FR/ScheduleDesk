using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Net.Http.Json;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;

namespace ScheduleDesk.Desktop.Services;

/// <summary>
/// Supervises the local Python backend process and wraps loopback JSON API calls.
/// </summary>
public sealed class BackendClient : IDisposable
{
    private static readonly TimeSpan DefaultRequestTimeout = TimeSpan.FromSeconds(75);
    private const long MaxResponseBytes = 32 * 1024 * 1024;
    private readonly HttpClient _httpClient = new(new HttpClientHandler
    {
        UseProxy = false,
        AllowAutoRedirect = false
    })
    {
        Timeout = Timeout.InfiniteTimeSpan,
        MaxResponseContentBufferSize = MaxResponseBytes
    };
    private Process? _backendProcess;
    private bool _ownsBackend;
    private string? _apiAuthSecret;

    public int Port { get; private set; } = 3898;
    public Uri ApiRoot => new($"http://127.0.0.1:{Port}/");
    public bool HasOwnedRunningBackend => _ownsBackend && _backendProcess is { HasExited: false };

    public static string NativeExecutablePath =>
        ResolveTrustedLauncherPath(Environment.GetEnvironmentVariable("SCHEDULE_DESK_DESKTOP_PATH"))
        ?? Process.GetCurrentProcess().MainModule?.FileName
        ?? Environment.ProcessPath
        ?? "";

    public static bool IsSafeLocalDirectoryPath(string? candidatePath)
    {
        if (string.IsNullOrWhiteSpace(candidatePath)) return false;
        var trimmed = candidatePath.Trim();
        if (trimmed.IndexOfAny(['\r', '\n', '\0']) >= 0) return false;
        if (trimmed.StartsWith(@"\\", StringComparison.Ordinal)) return false;
        if (!Path.IsPathFullyQualified(trimmed)) return false;
        // Reject Windows Shell CLSID namespace folders such as foo.{...}.
        if (trimmed.Contains(".{", StringComparison.Ordinal)) return false;
        try
        {
            var fullPath = Path.GetFullPath(trimmed);
            return Uri.TryCreate(fullPath, UriKind.Absolute, out var parsedUri) && !parsedUri.IsUnc;
        }
        catch
        {
            return false;
        }
    }

    private static string? ResolveTrustedLauncherPath(string? candidatePath)
    {
        if (string.IsNullOrWhiteSpace(candidatePath)) return null;
        var trimmed = candidatePath.Trim();
        if (trimmed.IndexOfAny(['"', '%', '\r', '\n', '\0']) >= 0) return null;
        if (trimmed.StartsWith(@"\\", StringComparison.Ordinal) || !Path.IsPathFullyQualified(trimmed)) return null;
        if (!trimmed.EndsWith(".exe", StringComparison.OrdinalIgnoreCase)) return null;
        try
        {
            var fullCandidate = Path.GetFullPath(trimmed);
            var baseDir = Path.GetFullPath(AppContext.BaseDirectory)
                .TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar)
                + Path.DirectorySeparatorChar;
            if (!fullCandidate.StartsWith(baseDir, StringComparison.OrdinalIgnoreCase)) return null;
            return File.Exists(fullCandidate) ? fullCandidate : null;
        }
        catch
        {
            return null;
        }
    }

    public async Task EnsureStartedAsync()
    {
        Port = ReadConfiguredPort();
        _httpClient.BaseAddress = ApiRoot;
        if (await IsHealthyAsync()) return;

        var backendPath = ResolveBackendExecutablePath();
        if (!File.Exists(backendPath))
        {
            throw new FileNotFoundException(
                "缺少 ScheduleDesk-Backend.exe。请把后台文件和本程序放在同一个文件夹。",
                backendPath);
        }

        _apiAuthSecret = Convert.ToBase64String(RandomNumberGenerator.GetBytes(32))
            .TrimEnd('=')
            .Replace('+', '-')
            .Replace('/', '_');
        _httpClient.DefaultRequestHeaders.Remove("X-ScheduleDesk-Token");
        _httpClient.DefaultRequestHeaders.Add("X-ScheduleDesk-Token", _apiAuthSecret);

        var startInfo = new ProcessStartInfo(backendPath, "--server-only")
        {
            UseShellExecute = false,
            CreateNoWindow = true,
            WorkingDirectory = Path.GetDirectoryName(backendPath) ?? AppContext.BaseDirectory
        };
        startInfo.Environment["SCHEDULE_DESK_DESKTOP_PATH"] = NativeExecutablePath;
        startInfo.Environment["SCHEDULE_DESK_API_SECRET"] = _apiAuthSecret;
        _backendProcess = Process.Start(startInfo);
        _ownsBackend = true;

        var ready = await WaitUntilReadyAsync();
        if (!ready)
        {
            throw new InvalidOperationException("本机服务没有启动。请检查 runtime\\app.log 中的错误记录。");
        }
    }

    public async Task<bool> IsHealthyAsync()
    {
        try
        {
            using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(2));
            using var response = await _httpClient.GetAsync(ApiRoot + "api/health", cts.Token);
            if (!response.IsSuccessStatusCode) return false;
            var health = await response.Content.ReadFromJsonAsync<JsonObject>(cancellationToken: cts.Token);
            if (health?["service"]?.GetValue<string>() == "schedule-desk" &&
                health["api_version"]?.GetValue<int>() == 25)
            {
                if (health["auth_required"]?.GetValue<bool>() == true && string.IsNullOrEmpty(_apiAuthSecret))
                {
                    throw new InvalidOperationException("日程台已在运行中，请切换到已打开的窗口，或先关闭后台进程后重试。");
                }
                return true;
            }
            throw new InvalidOperationException($"本机端口 {Port} 正被旧版或其它服务使用，请关闭它后重新打开本软件。");
        }
        catch (Exception error) when (error is HttpRequestException or OperationCanceledException or System.Text.Json.JsonException)
        {
            return false;
        }
    }

    public async Task<JsonObject> GetJsonAsync(string path, TimeSpan? timeout = null)
    {
        using var cts = new CancellationTokenSource(timeout ?? DefaultRequestTimeout);
        using var response = await _httpClient.GetAsync(path, cts.Token);
        return await ParseResponseAsync(response, cts.Token);
    }

    public async Task<JsonObject> PostJsonAsync(string path, JsonNode? body = null, TimeSpan? timeout = null)
    {
        var json = (body ?? new JsonObject()).ToJsonString();
        using var content = new StringContent(json, Encoding.UTF8, "application/json");
        using var cts = new CancellationTokenSource(timeout ?? DefaultRequestTimeout);
        using var response = await _httpClient.PostAsync(path, content, cts.Token);
        return await ParseResponseAsync(response, cts.Token);
    }

    public async Task ShutdownOwnedBackendAsync()
    {
        if (!_ownsBackend || _backendProcess is null || _backendProcess.HasExited) return;
        try
        {
            using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(2));
            using var content = new StringContent("{}", Encoding.UTF8, "application/json");
            using var response = await _httpClient.PostAsync("api/shutdown", content, cts.Token);
        }
        catch
        {
            // Proceed to process exit check and forced kill if HTTP shutdown fails.
        }

        try
        {
            await _backendProcess.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(8));
        }
        catch
        {
            try { _backendProcess.Kill(entireProcessTree: true); }
            catch { }
        }
    }

    public void Dispose() => _httpClient.Dispose();

    private async Task<bool> WaitUntilReadyAsync()
    {
        for (var attempt = 0; attempt < 60; attempt++)
        {
            await Task.Delay(500);
            if (await IsHealthyAsync()) return true;
            if (_backendProcess?.HasExited == true) return false;
        }
        return false;
    }

    private static string ResolveBackendExecutablePath()
    {
        var directPath = Path.Combine(AppContext.BaseDirectory, "ScheduleDesk-Backend.exe");
        if (File.Exists(directPath)) return directPath;
#if DEBUG
        // Dev fallback: locate staged backend in ancestor dist-native folders only in Debug builds.
        var probeDir = new DirectoryInfo(AppContext.BaseDirectory);
        for (var depth = 0; depth < 6 && probeDir is not null; depth++, probeDir = probeDir.Parent)
        {
            foreach (var subDir in new[] { "release-scheduledesk", "backend-stage" })
            {
                var candidate = Path.Combine(probeDir.FullName, "dist-native", subDir, "ScheduleDesk-Backend.exe");
                if (File.Exists(candidate)) return candidate;
            }
        }
#endif
        return directPath;
    }

    private static int ReadConfiguredPort()
    {
        var configPath = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "ScheduleDesk",
            "config.json");
        try
        {
            var node = JsonNode.Parse(File.ReadAllText(configPath));
            return Math.Clamp((int?)node?["port"] ?? 3898, 1024, 65535);
        }
        catch
        {
            return 3898;
        }
    }

    private static async Task<JsonObject> ParseResponseAsync(HttpResponseMessage response, CancellationToken cancellationToken)
    {
        var rawText = await response.Content.ReadAsStringAsync(cancellationToken);
        JsonObject payload;
        try { payload = JsonNode.Parse(rawText) as JsonObject ?? new JsonObject(); }
        catch { payload = new JsonObject(); }

        if (!response.IsSuccessStatusCode || payload["ok"]?.GetValue<bool>() == false)
        {
            var message = payload["error"]?.GetValue<string>() ?? $"请求失败 ({(int)response.StatusCode})";
            throw new InvalidOperationException(message);
        }
        return payload;
    }
}
