using System;
using System.IO;
using UnityEngine;

public static class EgoCaptureDataSelfTest
{
    public static void Run()
    {
        // A real joint at the origin is valid, while a missing joint has no bit.
        var raw = new Pose[26];
        var flags = new bool[26];
        for (int i = 0; i < 26; i++) raw[i] = new Pose(Vector3.zero, Quaternion.identity);
        flags[1] = flags[25] = true;
        var fusion = new EgoWristFusion();
        var result = fusion.Process(0, false, default, true, raw, flags);
        Require(EgoCaptureDataWriter.ValidMask(result.jointValid) == ((1u << 1) | (1u << 25)),
            "raw fallback lost partial validity or rejected a joint at origin");
        result = fusion.Process(0.01, false, default, false, raw, flags);
        Require(EgoCaptureDataWriter.ValidMask(result.jointValid) == 0,
            "untracked hand emitted valid joints");
        fusion.Reset();
        for (int i = 0; i < 100; i++)
        {
            var tracker = new Pose(new Vector3(i * 0.0001f, 0.8f, 0.2f), Quaternion.identity);
            raw[1] = new Pose(tracker.position + Vector3.up * 0.04f, Quaternion.identity);
            result = fusion.Process(i / 90.0, true, tracker, true, raw, flags);
        }
        result = fusion.Process(100 / 90.0, true,
            new Pose(new Vector3(0.01f, 0.8f, 0.2f), Quaternion.identity), false, raw, flags);
        Require(result.source == "tracker_wrist_only" &&
            EgoCaptureDataWriter.ValidMask(result.jointValid) == 2,
            "wrist-only frame was labelled as a full hand");

        string directory = Path.Combine(Path.GetTempPath(), "pico-capture-test-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        try
        {
            string config = Path.Combine(directory, "capture_config.json");
            File.WriteAllText(config, "{\"task_id\":\"task-test\",\"task_description\":\"拿起杯子\"}");
            using (var data = new EgoCaptureDataWriter(directory, config, 100, DateTime.UtcNow,
                1280, 960, 60, "Device", new[] { "Palm", "Wrist" }))
            {
                data.SaveCameraCalibration(new EgoCaptureDataWriter.CameraCalibration {
                    intrinsics_valid = false, intrinsics_result = "unavailable"
                });
                data.WritePose(0, 10, 100.01, 100.012, DateTime.UtcNow.Ticks, true, true, 3, true,
                    flags, flags, flags, flags, new int[26], new int[26]);
                data.OriginChanged(100.02, "Floor");
                data.Complete("volume_minus", 101, DateTime.UtcNow, 1, 1, 2, 1, 0, 0, "saved", "");
            }
            var metadata = JsonUtility.FromJson<EgoCaptureDataWriter.SessionMetadata>(
                File.ReadAllText(Path.Combine(directory, "metadata.json")));
            Require(metadata.session_state == "complete" && metadata.task.task_id == "task-test" &&
                metadata.tracking_origin_changes == 1 && metadata.left_tracker_id == 2,
                "metadata/config round trip failed");
            Require(File.ReadAllText(Path.Combine(directory, "joint_validity.txt")).Contains("33554434"),
                "joint bitmask was not written");
            Require(File.ReadAllText(Path.Combine(directory, "pose_timestamps.txt")).Contains("10000000"),
                "pose clock is not relative to recording origin");
            Require(File.ReadAllLines(Path.Combine(directory, "events.jsonl")).Length == 2,
                "capture lifecycle/origin events missing");
            // Pauses and failed video finalization must never look complete.
            using (var data = new EgoCaptureDataWriter(directory, config, 100, DateTime.UtcNow,
                1280, 960, 60, "Device", new[] { "Palm", "Wrist" }))
                data.Complete("application_paused", 101, DateTime.UtcNow, 1, 1, 0, 0, 0, 0, "saved", "");
            metadata = JsonUtility.FromJson<EgoCaptureDataWriter.SessionMetadata>(
                File.ReadAllText(Path.Combine(directory, "metadata.json")));
            Require(metadata.session_state == "incomplete", "paused recording marked complete");
            using (var data = new EgoCaptureDataWriter(directory, config, 100, DateTime.UtcNow,
                1280, 960, 60, "Device", new[] { "Palm", "Wrist" }, "mac_start"))
                data.Complete("mac_stop", 101, DateTime.UtcNow, 1, 1, 0, 0, 0, 0, "saved", "");
            metadata = JsonUtility.FromJson<EgoCaptureDataWriter.SessionMetadata>(
                File.ReadAllText(Path.Combine(directory, "metadata.json")));
            Require(metadata.session_state == "complete" && metadata.stop_reason == "mac_stop" &&
                File.ReadAllText(Path.Combine(directory, "events.jsonl")).Contains("mac_start"),
                "Mac-controlled capture lost completion state or trigger source");
        }
        finally { Directory.Delete(directory, true); }
        Debug.Log("EGO_CAPTURE_DATA_SELF_TEST_PASS");
    }

    private static void Require(bool valid, string message)
    {
        if (!valid) throw new Exception("EgoCaptureDataSelfTest: " + message);
    }
}
