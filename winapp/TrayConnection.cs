using System.Net.Http.Headers;

namespace Amane;

internal sealed class TrayConnection(string baseUrl, string? configuredToken = null, string? dataDir = null)
{
    private readonly string? _tokenPath = configuredToken is null && dataDir is not null
        ? Path.Combine(dataDir, "token")
        : null;
    private volatile string _token = configuredToken is null or "off" ? "" : configuredToken;

    internal string BaseUrl { get; } = baseUrl;
    internal string Token => _token;

    internal bool TryLoadToken()
    {
        if (_tokenPath is null || _token.Length > 0)
        {
            return true;
        }

        try
        {
            _token = File.ReadAllText(_tokenPath).Trim();
            return _token.Length > 0;
        }
        catch (IOException)
        {
            return false;
        }
        catch (UnauthorizedAccessException)
        {
            return false;
        }
    }

    internal HttpRequestMessage CreateRequest(HttpMethod method, string path)
    {
        var req = new HttpRequestMessage(method, BaseUrl + path);
        var token = Token;
        if (token.Length > 0)
        {
            req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
        }

        return req;
    }
}
