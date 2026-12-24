using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using UnityEngine;

// Only reachable through localhost/ADB forwarding. No files or shell commands
// are exposed. All Unity/XR calls and explicit recording commands run on Update.
public sealed class EgoMacHttpServer : IDisposable
{
    public const string ControlHeader = "pico-mac-v1";
    public sealed class Command { public string action, id; }
    private readonly TcpListener listener;
    private readonly Thread thread;
    private readonly object gate = new object();
    private readonly Queue<Command> commands = new Queue<Command>();
    private readonly HashSet<string> seen = new HashSet<string>();
    private readonly Queue<string> seenOrder = new Queue<string>();
    private volatile bool closed;
    private string status = "{\"protocol\":\"pico_mac/1.0\",\"state\":\"starting\"}";
    private byte[] jpeg;
    private long imageSequence;
    private long lastPollTicks;
    public int Port => ((IPEndPoint)listener.LocalEndpoint).Port;
    public bool HasClient => DateTime.UtcNow.Ticks - Interlocked.Read(ref lastPollTicks) < TimeSpan.TicksPerSecond * 3;

    public EgoMacHttpServer(int port = 8765)
    {
        listener = new TcpListener(IPAddress.Loopback, port);
        listener.Start(8);
        thread = new Thread(Serve) { IsBackground = true, Name = "EgoMacHTTP" };
        thread.Start();
    }
    public void Publish(string json) { lock (gate) status = json; }
    public void PublishJpeg(byte[] bytes) { lock (gate) { jpeg = bytes; imageSequence++; } }
    public Command TakeCommand() { lock (gate) return commands.Count == 0 ? null : commands.Dequeue(); }
    private void Serve()
    {
        while (!closed)
        {
            try
            {
                using (TcpClient client = listener.AcceptTcpClient())
                {
                    client.ReceiveTimeout = 1500; client.SendTimeout = 1500; client.NoDelay = true;
                    Handle(client.GetStream());
                }
            }
            catch (Exception) { if (closed) return; }
        }
    }
    private void Handle(NetworkStream stream)
    {
        // A bounded, header-only HTTP protocol; all supported POSTs have no body.
        var header = new List<byte>();
        int state = 0;
        while (header.Count < 8192 && state != 4)
        {
            int b = stream.ReadByte(); if (b < 0) return;
            header.Add((byte)b);
            state = (state == 0 || state == 2) ? (b == 13 ? state + 1 : 0) : (b == 10 ? state + 1 : 0);
        }
        if (state != 4) { Reply(stream, 400, "application/json", "{\"error\":\"headers_too_large\"}"); return; }
        string[] lines = Encoding.ASCII.GetString(header.ToArray()).Split(new[] { "\r\n" }, StringSplitOptions.None);
        string[] request = lines[0].Split(' ');
        if (request.Length != 3) { Reply(stream, 400, "application/json", "{}"); return; }
        var fields = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        for (int i = 1; i < lines.Length; i++)
        {
            int colon = lines[i].IndexOf(':');
            if (colon > 0) fields[lines[i].Substring(0, colon)] = lines[i].Substring(colon + 1).Trim();
        }
        if (request[0] == "GET" && request[1] == "/v1/status")
        {
            Interlocked.Exchange(ref lastPollTicks, DateTime.UtcNow.Ticks);
            string json; lock (gate) json = status;
            Reply(stream, 200, "application/json", json); return;
        }
        if (request[0] == "GET" && request[1] == "/v1/frame.jpg")
        {
            byte[] bytes; long sequence; lock (gate) { bytes = jpeg; sequence = imageSequence; }
            Reply(stream, bytes == null ? 503 : 200, "image/jpeg", bytes ?? new byte[0],
                "X-Ego-Frame-Sequence: " + sequence + "\r\n"); return;
        }
        if (request[0] == "POST" && (request[1] == "/v1/record/start" || request[1] == "/v1/record/stop" || request[1] == "/v1/record/calibrate"))
        {
            if (fields.ContainsKey("Origin") || !fields.TryGetValue("X-Ego-Control", out string token) || token != ControlHeader)
            { Reply(stream, 403, "application/json", "{\"error\":\"control_header_required\"}"); return; }
            if (!fields.TryGetValue("X-Ego-Request-Id", out string id) || !Guid.TryParse(id, out _))
            { Reply(stream, 400, "application/json", "{\"error\":\"request_id_required\"}"); return; }
            lock (gate)
            {
                if (!seen.Contains(id))
                {
                    if (commands.Count >= 8) { Reply(stream, 429, "application/json", "{}"); return; }
                    seen.Add(id); seenOrder.Enqueue(id);
                    while (seenOrder.Count > 128) seen.Remove(seenOrder.Dequeue());
                    commands.Enqueue(new Command { action = request[1].EndsWith("calibrate") ? "calibrate" : request[1].EndsWith("start") ? "start" : "stop", id = id });
                }
            }
            Reply(stream, 202, "application/json", "{\"accepted\":true}"); return;
        }
        Reply(stream, 404, "application/json", "{\"error\":\"not_found\"}");
    }
    private static void Reply(Stream stream, int code, string type, string value) => Reply(stream, code, type, Encoding.UTF8.GetBytes(value));
    private static void Reply(Stream stream, int code, string type, byte[] bytes, string extraHeaders = "")
    {
        byte[] head = Encoding.ASCII.GetBytes("HTTP/1.1 " + code + " Result\r\nContent-Type: " + type +
            "\r\nContent-Length: " + bytes.Length + "\r\n" + extraHeaders + "Cache-Control: no-store\r\nConnection: close\r\n\r\n");
        stream.Write(head, 0, head.Length); stream.Write(bytes, 0, bytes.Length);
    }
    public void Dispose() { closed = true; listener.Stop(); thread.Join(1700); }
}

public sealed class EgoMacBridge : MonoBehaviour
{
    public const int BuildCode = 28;
    private EgoMacHttpServer server;
    private EgoCaptureRecorder recorder;
    private double nextPose, nextImage;
    private string lastId = "", lastResult = "";
    private void Start()
    {
        recorder = GetComponent<EgoCaptureRecorder>();
        try { server = new EgoMacHttpServer(); Debug.Log("EgoMacBridge listening on localhost:8765"); }
        catch (Exception e) { Debug.LogError("EgoMacBridge: " + e.Message); }
    }
    private void LateUpdate()
    {
        if (server == null || recorder == null) return;
        var command = server.TakeCommand();
        if (command != null)
        {
            lastId = command.id; lastResult = recorder.MacControl(command.action);
            Debug.Log("EgoMacBridge command " + command.action + " result=" + lastResult);
            nextPose = 0;
        }
        if (!server.HasClient) return;
        double now = Time.realtimeSinceStartupAsDouble;
        if (now >= nextPose)
        {
            nextPose = now + 1.0 / 12;
            try { server.Publish(JsonUtility.ToJson(recorder.MacSnapshot(lastId, lastResult))); }
            catch (Exception e) { Debug.LogWarning("EgoMacBridge status: " + e.Message); }
        }
        if (now >= nextImage)
        {
            nextImage = now + (recorder.IsRecording ? 0.5 : 0.2);
            try { byte[] bytes = recorder.MacPreviewJpeg(recorder.IsRecording); if (bytes != null) server.PublishJpeg(bytes); }
            catch (Exception e) { Debug.LogWarning("EgoMacBridge preview: " + e.Message); }
        }
    }
    private void OnDestroy() { server?.Dispose(); recorder?.DisposeMacPreview(); }
}
