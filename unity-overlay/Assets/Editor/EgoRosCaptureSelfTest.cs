using System;
using System.Globalization;
using System.IO;
using UnityEngine;

public static class EgoRosCaptureSelfTest
{
    public static void Run()
    {
        Require(EgoRosCaptureWriter.PositionToFlu(Vector3.forward) == Vector3.right,
            "Unity forward must become ROS +x");
        Require(EgoRosCaptureWriter.PositionToFlu(Vector3.right) == Vector3.down,
            "Unity right must become ROS -y");
        Require(EgoRosCaptureWriter.PositionToFlu(Vector3.up) == Vector3.forward,
            "Unity up must become ROS +z");
        // Position and orientation must implement the SAME basis change.
        // Merely permuting quaternion components like a position fails this test.
        for (int i = 0; i < 100; i++)
        {
            Quaternion q = Quaternion.Euler(i * 3.7f, -i * 1.1f, i * 2.3f);
            Vector3 p = new Vector3(0.03f * i, 0.7f, -0.01f * i);
            Vector3 point = new Vector3(0.2f, -0.4f, 0.8f);
            Vector3 expected = EgoRosCaptureWriter.PositionToFlu(p + q * point);
            Vector3 actual = EgoRosCaptureWriter.PositionToFlu(p) +
                EgoRosCaptureWriter.RotationToFlu(q) * EgoRosCaptureWriter.PositionToFlu(point);
            Require(Vector3.Distance(expected, actual) < 0.00001f,
                "coordinate conversion mirrored or rotated a joint incorrectly");
            Quaternion q2 = Quaternion.Euler(-i, 37, 15);
            Require(Quaternion.Angle(EgoRosCaptureWriter.RotationToFlu(q * q2),
                EgoRosCaptureWriter.RotationToFlu(q) * EgoRosCaptureWriter.RotationToFlu(q2)) < 0.1f,
                "relative rotation composition changed");
        }

        var fusion = new EgoWristFusion();
        var raw = new Pose[26];
        var flags = new bool[26];
        for (int i = 0; i < 26; i++) flags[i] = true;
        Pose tracker = default;
        EgoWristFusion.Result result = default;
        for (int i = 0; i < 120; i++)
        {
            tracker = new Pose(new Vector3(i * 0.0003f, 1, 0.2f), Quaternion.Euler(5, i * 0.2f, 10));
            Pose wrist = new Pose(tracker.position + tracker.rotation * new Vector3(0.02f, 0.03f, -0.01f),
                tracker.rotation * Quaternion.Euler(12, -5, 20));
            for (int j = 0; j < 26; j++) raw[j] = new Pose(wrist.position +
                wrist.rotation * new Vector3(j * 0.002f, 0, 0), wrist.rotation);
            raw[1] = wrist;
            result = fusion.Process(i / 90.0, true, tracker, true, raw, flags);
        }
        Require(result.calibrationFrozen, "test fixture did not calibrate");
        Pose rt = EgoRosCaptureWriter.PoseToFlu(tracker);
        Vector3 offset = EgoRosCaptureWriter.PositionToFlu(result.trackerLocalWristOffset);
        Quaternion relative = EgoRosCaptureWriter.RotationToFlu(result.trackerToWristRotation);
        Pose expectedWrist = EgoRosCaptureWriter.PoseToFlu(result.joints[1]);
        Require(Vector3.Distance(rt.position + rt.rotation * offset, expectedWrist.position) < 0.00001f,
            "converted mount translation does not reconstruct the converted wrist");
        Require(Quaternion.Angle(rt.rotation * relative, expectedWrist.rotation) < 0.1f,
            "converted mount rotation does not reconstruct the converted wrist");

        string directory = Path.Combine(Path.GetTempPath(), "pico-ros-test-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        try
        {
            using (var writer = new EgoRosCaptureWriter(directory))
            {
                writer.WriteHands(7, 300, new Pose(Vector3.up, Quaternion.identity),
                    raw, raw, 11, 22, result, result);
                writer.WriteTracker(7, 300, 11, 0, true, tracker);
            }
            var c = CultureInfo.InvariantCulture;
            string[] hand = DataRow(Path.Combine(directory, "ros", "poses.txt"));
            string[] tr = DataRow(Path.Combine(directory, "ros", "tracker.txt"));
            Require(hand.Length == 373 && tr.Length == 12, "converted row layout changed");
            Require(hand[0] == "7" && hand[1] == "300" && tr[2] == "11",
                "coordinate conversion changed sample identity or device ID");
            Require(float.Parse(hand[2], c) == 0 && float.Parse(hand[3], c) == 0 &&
                float.Parse(hand[4], c) == 1, "head and hands do not share the FLU reference");
            Require(DataRow(Path.Combine(directory, "ros", "fusion_status.txt")).Length == 18,
                "converted calibration row layout changed");
            Require(File.ReadAllText(Path.Combine(directory, "ros", "coordinates.json")).Contains("pico_tracking_flu"),
                "converted coordinates were not labelled");
        }
        finally { Directory.Delete(directory, true); }
        Debug.Log("EGO_ROS_CAPTURE_SELF_TEST_PASS");
    }

    private static string[] DataRow(string path)
    {
        foreach (string line in File.ReadLines(path))
            if (!line.StartsWith("#") && !string.IsNullOrWhiteSpace(line))
                return line.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
        throw new Exception("Missing test data row: " + path);
    }

    private static void Require(bool valid, string message)
    {
        if (!valid) throw new Exception("EgoRosCaptureSelfTest: " + message);
    }
}
