using System;
using System.Globalization;
using System.IO;
using UnityEngine;

public static class EgoEefCaptureSelfTest
{
    public static void Run()
    {
        // Device regression: uncorrected SDK extrinsics put visible wrists behind RGB.
        Pose sdkMount = new Pose(new Vector3(-0.032016028f, -0.002145082f, -0.06804255f),
            new Quaternion(0.99999356f, 0.002713869f, -0.000547419f, -0.002271494f));
        Pose correctedMount = EgoEefCaptureWriter.SdkExtrinsicsToUnityCamera(sdkMount);
        Require(correctedMount.position == sdkMount.position,
            "camera axis correction moved the optical centre");
        Pose forwardWrist = new Pose(new Vector3(0.1f, -0.2f, 0.5f), Quaternion.identity);
        Pose correctedRelative = EgoEefCaptureWriter.RelativeTo(correctedMount, forwardWrist);
        Pose correctedOptical = EgoEefCaptureWriter.CameraFluToOptical(
            EgoRosCaptureWriter.PoseToFlu(correctedRelative));
        Require(correctedOptical.position.z > 0.5f && correctedOptical.position.x > 0 &&
            correctedOptical.position.y > 0, "front/right/down point has incorrect optical axes");
        // Match the independent PICO Enterprise helper, including multiplication order.
        Pose nativeMount = new Pose(new Vector3(0.03f, -0.02f, -0.08f), Quaternion.Euler(174, 11, -8));
        var parameters = new Unity.XR.PICO.TOBSupport.RGBCameraParams {
            x = nativeMount.position.x, y = nativeMount.position.y, z = nativeMount.position.z,
            rx = nativeMount.rotation.x, ry = nativeMount.rotation.y,
            rz = nativeMount.rotation.z, rw = nativeMount.rotation.w
        };
        Pose official = Unity.XR.PICO.TOBSupport.PXR_EnterprisePlugin.ToRGBCameraPose(parameters,
            new Pose(Vector3.zero, Quaternion.identity));
        Pose fromSdk = EgoEefCaptureWriter.SdkExtrinsicsToUnityCamera(
            Unity.XR.PICO.TOBSupport.PXR_EnterprisePlugin.ToUnityPose(nativeMount));
        Require(Vector3.Distance(official.position, fromSdk.position) < 1e-6f &&
            Quaternion.Angle(official.rotation, fromSdk.rotation) < 0.1f,
            "camera axis correction differs from PICO ToRGBCameraPose");
        Pose mount = new Pose(new Vector3(-0.035f, -0.025f, 0.08f), Quaternion.Euler(3, 7, -2));
        Pose cameraWrist = new Pose(new Vector3(0.12f, -0.25f, 0.6f), Quaternion.Euler(15, -25, 40));
        for (int i = 0; i < 100; i++)
        {
            Pose head = new Pose(new Vector3(i * 0.01f, 1.5f, -0.5f), Quaternion.Euler(i, i * 2.3f, -i * 0.2f));
            Pose camera = EgoEefCaptureWriter.Compose(head, mount);
            Pose worldWrist = EgoEefCaptureWriter.Compose(camera, cameraWrist);
            Pose relative = EgoEefCaptureWriter.RelativeTo(camera, worldWrist);
            Require(Vector3.Distance(relative.position, cameraWrist.position) < 1e-5f &&
                Quaternion.Angle(relative.rotation, cameraWrist.rotation) < 0.1f,
                "camera/head transform direction is wrong or camera offset was ignored");
            // Re-expressing the whole tracking origin must not change camera-relative EEF.
            Pose recenter = new Pose(new Vector3(2, -3, 1), Quaternion.Euler(20, -45, 10));
            Pose recentered = EgoEefCaptureWriter.RelativeTo(EgoEefCaptureWriter.Compose(recenter, camera),
                EgoEefCaptureWriter.Compose(recenter, worldWrist));
            Require(Vector3.Distance(recentered.position, relative.position) < 1e-5f &&
                Quaternion.Angle(recentered.rotation, relative.rotation) < 0.1f,
                "tracking-origin re-expression changed relative EEF");
        }
        Pose optical = EgoEefCaptureWriter.CameraFluToOptical(new Pose(Vector3.right, Quaternion.identity));
        Require(Vector3.Distance(optical.position, Vector3.forward) < 1e-5f,
            "camera FLU +x must become optical +z");
        Vector3 point = new Vector3(0.2f, -0.1f, 0.3f);
        Pose flu = EgoRosCaptureWriter.PoseToFlu(cameraWrist);
        Pose op = EgoEefCaptureWriter.CameraFluToOptical(flu);
        Vector3 transformed = flu.position + flu.rotation * point;
        Vector3 expected = new Vector3(-transformed.y, -transformed.z, transformed.x);
        Require(Vector3.Distance(op.position + op.rotation * point, expected) < 1e-5f,
            "optical export changed the wrist child axes or only converted translation");

        string directory = Path.Combine(Path.GetTempPath(), "pico-eef-test-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        try
        {
            Pose[] raw = new Pose[26];
            bool[] valid = new bool[26]; valid[1] = true;
            for (int i = 0; i < 26; i++) raw[i] = new Pose(Vector3.zero, Quaternion.identity);
            var fused = new EgoWristFusion.Result {
                joints = raw, jointValid = valid, source = "tracker_wrist_only", calibrationFrozen = true
            };
            using (var writer = new EgoEefCaptureWriter(directory))
            {
                Require(writer.SetCameraExtrinsics(true, new Pose(Vector3.zero, Quaternion.identity)),
                    "identity mount is a valid extrinsic");
                writer.WriteFrame(0, 1234567, 3, new Pose(Vector3.zero, Quaternion.identity), true,
                    raw, raw, valid, new bool[26], 11, 22, fused, fused);
                writer.WriteFrame(1, 2234567, 3, default, false,
                    raw, raw, valid, new bool[26], 11, 22, fused, fused);
                Require(!writer.SetCameraExtrinsics(true, default), "zero quaternion accepted as camera extrinsic");
                writer.WriteFrame(2, 3234567, 3, new Pose(Vector3.zero, Quaternion.identity), true,
                    raw, raw, valid, new bool[26], 11, 22, fused, fused);
            }
            string[] rows = File.ReadAllLines(Path.Combine(directory, "ros", "eef_camera.csv"));
            Require(rows.Length == 13, "each pose frame must write both hands and both streams");
            string[] zero = rows[1].Split(',');
            Require(zero.Length == 18 && zero[1] == "1234567" && zero[2] == "3" &&
                zero[7] == "1" && float.Parse(zero[11], CultureInfo.InvariantCulture) == 0,
                "valid wrist at origin was discarded or sample identity changed");
            Require(rows[2].Split(',')[7] == "0" && rows[2].Contains("NaN"),
                "missing raw hand was emitted as a real pose");
            Require(rows[4].Split(',')[7] == "1" && rows[4].Contains("tracker_wrist_only,22,1"),
                "tracker-only wrist was lost or source/ID omitted");
            for (int i = 5; i < rows.Length; i++)
                Require(rows[i].Split(',')[7] == "0" && rows[i].Contains("NaN"),
                    "camera EEF remained valid without head pose or extrinsics");
            string[] tracking = File.ReadAllLines(Path.Combine(directory, "ros", "eef_tracking.csv"));
            Require(tracking[5].Split(',')[7] == "1", "head dropout incorrectly invalidated tracking-space wrist");
        }
        finally { Directory.Delete(directory, true); }
        Debug.Log("EGO_EEF_CAPTURE_SELF_TEST_PASS");
        ReplayFromCommandLine();
    }

    private static void ReplayFromCommandLine()
    {
        string[] args = Environment.GetCommandLineArgs();
        int a = Array.IndexOf(args, "-egoEefReplay"), b = Array.IndexOf(args, "-egoEefReplayOutput");
        if (a < 0) return;
        Require(a + 1 < args.Length && b >= 0 && b + 1 < args.Length, "replay paths missing");
        string input = Path.GetFullPath(args[a + 1]), output = Path.GetFullPath(args[b + 1]);
        Require(input != output && !Directory.Exists(Path.Combine(output, "ros")), "replay must use a fresh output directory");
        Directory.CreateDirectory(output);
        var calibration = JsonUtility.FromJson<EgoCaptureDataWriter.CameraCalibration>(
            File.ReadAllText(Path.Combine(input, "camera_calibration.json")));
        string[][] raw = ReadRows(input, "poses.txt"), fusedRows = ReadRows(input, "poses_fused.txt"),
            validity = ReadRows(input, "joint_validity.txt"), clocks = ReadRows(input, "pose_timestamps.txt"),
            leftStatus = ReadRows(input, "fusion_status_left.txt"), rightStatus = ReadRows(input, "fusion_status.txt");
        Require(raw.Length == fusedRows.Length && raw.Length == validity.Length && raw.Length == clocks.Length,
            "replay source streams do not align");
        using (var writer = new EgoEefCaptureWriter(output))
        {
            Require(writer.SetCameraExtrinsics(calibration.extrinsics_valid,
                new Pose(calibration.sdk_extrinsics_position, calibration.sdk_extrinsics_rotation)), "replay camera extrinsics invalid");
            for (int i = 0; i < raw.Length; i++)
            {
                var l = ParseHand(raw[i], 9); var r = ParseHand(raw[i], 191);
                var lf = ParseHand(fusedRows[i], 9); var rf = ParseHand(fusedRows[i], 191);
                writer.WriteFrame(int.Parse(raw[i][0]), long.Parse(clocks[i][1]), int.Parse(clocks[i][5]),
                    ParsePose(raw[i], 2), validity[i][2] == "1" && validity[i][3] == "1" && validity[i][5] == "1",
                    l, r, ParseMask(validity[i][7]), ParseMask(validity[i][8]),
                    long.Parse(leftStatus[i][3]), long.Parse(rightStatus[i][3]),
                    new EgoWristFusion.Result { joints = lf, jointValid = ParseMask(validity[i][9]),
                        source = leftStatus[i][2], calibrationFrozen = leftStatus[i][13] == "1" },
                    new EgoWristFusion.Result { joints = rf, jointValid = ParseMask(validity[i][10]),
                        source = rightStatus[i][2], calibrationFrozen = rightStatus[i][13] == "1" });
            }
        }
        Pose corrected = EgoEefCaptureWriter.SdkExtrinsicsToUnityCamera(
            new Pose(calibration.sdk_extrinsics_position, calibration.sdk_extrinsics_rotation));
        calibration.unity_camera_in_head_position = corrected.position;
        calibration.unity_camera_in_head_rotation = corrected.rotation;
        File.WriteAllText(Path.Combine(output, "camera_calibration.json"), JsonUtility.ToJson(calibration, true));
        Debug.Log("EGO_EEF_REPLAY_PASS frames=" + raw.Length + " output=" + output);
    }

    private static string[][] ReadRows(string directory, string filename)
    {
        var rows = new System.Collections.Generic.List<string[]>();
        foreach (string line in File.ReadLines(Path.Combine(directory, filename)))
            if (!string.IsNullOrWhiteSpace(line) && !line.StartsWith("#"))
                rows.Add(line.Split((char[])null, StringSplitOptions.RemoveEmptyEntries));
        return rows.ToArray();
    }

    private static Pose ParsePose(string[] row, int i) => new Pose(
        new Vector3(Parse(row[i]), Parse(row[i + 1]), Parse(row[i + 2])),
        new Quaternion(Parse(row[i + 3]), Parse(row[i + 4]), Parse(row[i + 5]), Parse(row[i + 6])));
    private static float Parse(string x) => float.Parse(x, CultureInfo.InvariantCulture);
    private static Pose[] ParseHand(string[] row, int start)
    {
        var hand = new Pose[26];
        for (int i = 0; i < 26; i++) hand[i] = ParsePose(row, start + i * 7);
        return hand;
    }
    private static bool[] ParseMask(string value)
    {
        uint mask = uint.Parse(value); var valid = new bool[26];
        for (int i = 0; i < 26; i++) valid[i] = (mask & (1u << i)) != 0;
        return valid;
    }

    private static void Require(bool condition, string message)
    {
        if (!condition) throw new Exception("EgoEefCaptureSelfTest: " + message);
    }
}
