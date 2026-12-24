using System;
using System.IO;
using System.Net.Sockets;
using System.Text;
using UnityEngine;

public static class EgoMacBridgeSelfTest
{
    public static void Run()
    {
        using (var server = new EgoMacHttpServer(0))
        {
            server.Publish("{\"state\":\"ready\"}");
            Require(Request(server.Port, "GET", "/v1/status").Contains("\"state\":\"ready\""), "status not returned");
            Require(server.HasClient, "poll does not enable preview");
            Require(Request(server.Port, "GET", "/v1/frame.jpg").StartsWith("HTTP/1.1 503"), "missing preview must not look ready");
            server.PublishJpeg(new byte[] { 1, 2, 3 });
            Require(Request(server.Port, "GET", "/v1/frame.jpg").StartsWith("HTTP/1.1 200"), "JPEG not returned");
            Require(Request(server.Port, "POST", "/v1/record/start").StartsWith("HTTP/1.1 403") &&
                server.TakeCommand() == null, "unauthorised request queued a recording");
            string id = Guid.NewGuid().ToString();
            string fields = "X-Ego-Control: pico-mac-v1\r\nX-Ego-Request-Id: " + id + "\r\n";
            Require(Request(server.Port, "POST", "/v1/record/start", fields + "Origin: https://example.invalid\r\n")
                .StartsWith("HTTP/1.1 403"), "cross-origin recording allowed");
            Require(Request(server.Port, "POST", "/v1/record/start", fields).StartsWith("HTTP/1.1 202"), "explicit command rejected");
            Require(Request(server.Port, "POST", "/v1/record/start", fields).StartsWith("HTTP/1.1 202"), "duplicate acknowledgement missing");
            var command = server.TakeCommand();
            Require(command != null && command.action == "start" && command.id == id && server.TakeCommand() == null,
                "duplicate command enqueued twice");
            Require(Request(server.Port, "GET", "/v1/record/start").StartsWith("HTTP/1.1 404"), "GET can trigger recording");
            Require(Request(server.Port, "POST", "/v1/record/calibrate").StartsWith("HTTP/1.1 403"), "Calibration bypassed explicit control headers");
            string calibrationId = Guid.NewGuid().ToString();
            Require(Request(server.Port, "POST", "/v1/record/calibrate", "X-Ego-Control: pico-mac-v1\r\nX-Ego-Request-Id: " + calibrationId + "\r\n").StartsWith("HTTP/1.1 202"), "Calibration command rejected");
            var calibrationCommand = server.TakeCommand();
            Require(calibrationCommand != null && calibrationCommand.action == "calibrate" && calibrationCommand.id == calibrationId,
                "Calibration was routed as a task or stop command");
            Require(Request(server.Port, "GET", "/../../metadata.json").StartsWith("HTTP/1.1 404"), "arbitrary path exposed");
        }
        Debug.Log("EGO_MAC_BRIDGE_SELF_TEST_PASS");
    }
    private static string Request(int port, string method, string path, string fields = "")
    {
        using (var client = new TcpClient("127.0.0.1", port))
        {
            client.ReceiveTimeout = 3000;
            NetworkStream stream = client.GetStream();
            byte[] bytes = Encoding.ASCII.GetBytes(method + " " + path + " HTTP/1.1\r\nHost: localhost\r\n" + fields + "Content-Length: 0\r\n\r\n");
            stream.Write(bytes, 0, bytes.Length);
            using (var reader = new StreamReader(stream)) return reader.ReadToEnd();
        }
    }
    private static void Require(bool ok, string message) { if (!ok) throw new Exception("EgoMacBridgeSelfTest: " + message); }
}
