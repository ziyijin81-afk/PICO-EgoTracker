using System;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEngine;

// EEF means the PICO Wrist reference joint here, not an assumed robot TCP.
public sealed class EgoEefCaptureWriter : IDisposable
{
    [Serializable] private sealed class Coordinates
    {
        public string schema_version = "pico_eef/1.1";
        public string eef_definition = "OpenXR Wrist joint (index 1); robot TCP/URDF retargeting is not applied";
        public string representation = "full pose T_parent_child; position in metres; quaternion xyzw; not delta";
        public string tracking_frame = "pico_tracking_flu: right-handed, +x forward, +y left, +z up";
        public string camera_frame = "pico_rgb_left_flu: right-handed, +x forward, +y left, +z up";
        public string optical_frame = "pico_rgb_left_optical: right-handed, +x right, +y down, +z forward";
        public string child_frames = "left_wrist_sdk_flu / right_wrist_sdk_flu; PICO wrist-local axes re-expressed in FLU in all three files";
        public string streams = "pico_raw uses the original Wrist pose; fused uses the actual fusion/fallback output and its source flag";
        public string camera_transform = "T_tracking_camera = T_tracking_head * T_head_camera; T_camera_wrist = inverse(T_tracking_camera) * T_tracking_wrist";
        public string extrinsics_source = "PXR_CameraImage.GetCameraExtrinsics, after SDK handedness conversion, then camera-local Rx(180 degrees) to the Unity camera axes; pose is camera relative to XR device";
        public string camera_axis_correction = "T_head_camera_unity = T_head_camera_sdk * Rx(180 degrees); local rotation only, translation unchanged; follows PXR_EnterprisePlugin.ToRGBCameraPose";
        public string extrinsics_reference_url = "https://lf3-static.bytednsdoc.com/obj/eden-cn/sliheh7phbozbps/NativeSDK/3.0.0/NativeSdkSpec.html#xrGetCameraExtrinsicsPICO";
        public string optical_conversion = "p_optical=(-p_flu.y,-p_flu.z,p_flu.x); q_optical=q_optical_from_flu*q_flu; wrist child axes stay FLU";
        public string head_motion = "camera reference follows the current head pose; no stationary-camera assumption";
        public string timing = "one sample per pose_idx, t_ns from Unity monotonic read time; not exposure-synchronised; video_frames.txt maps RGB encode times";
        public string invalid_values = "valid=0 rows contain NaN for all seven pose values; never use them as a pose";
        public string origin_changes = "origin_epoch matches ../pose_timestamps.txt; tracking-frame trajectories must be segmented at epoch changes";
        public string camera_parameters = "../camera_calibration.json";
    }

    private static readonly CultureInfo C = CultureInfo.InvariantCulture;
    // Proper rotation from FLU camera parent axes to optical parent axes.
    private static readonly Quaternion OpticalFromFlu = new Quaternion(0.5f, -0.5f, 0.5f, 0.5f);
    // The SDK's handedness conversion does not change its camera-local axes.
    // PICO's ToRGBCameraPose additionally post-multiplies by local Rx(180).
    private static readonly Quaternion SdkFromUnityCamera = new Quaternion(1f, 0f, 0f, 0f);
    private readonly StreamWriter tracking, camera, optical, cameraPoses;
    private Pose cameraInHead;
    public bool CameraExtrinsicsValid { get; private set; }

    public EgoEefCaptureWriter(string sessionDirectory)
    {
        string directory = Path.Combine(sessionDirectory, "ros");
        Directory.CreateDirectory(directory);
        try
        {
            tracking = Open(directory, "eef_tracking.csv");
            camera = Open(directory, "eef_camera.csv");
            optical = Open(directory, "eef_camera_optical.csv");
            cameraPoses = Open(directory, "camera_poses.csv");
            const string header = "pose_idx,t_ns,origin_epoch,hand,stream,frame_id,child_frame_id,valid,source,tracker_id,calibration_frozen,x,y,z,qx,qy,qz,qw";
            tracking.WriteLine(header); camera.WriteLine(header); optical.WriteLine(header);
            cameraPoses.WriteLine("pose_idx,t_ns,origin_epoch,valid,frame_id,child_frame_id,x,y,z,qx,qy,qz,qw");
            File.WriteAllText(Path.Combine(directory, "eef_coordinates.json"),
                JsonUtility.ToJson(new Coordinates(), true), new UTF8Encoding(false));
        }
        catch { Dispose(); throw; }
    }

    private static StreamWriter Open(string directory, string name) =>
        new StreamWriter(Path.Combine(directory, name), false, new UTF8Encoding(false), 65536);

    private static bool Finite(float x) => !float.IsNaN(x) && !float.IsInfinity(x);
    public static bool ValidPose(Pose p) => Finite(p.position.x) && Finite(p.position.y) &&
        Finite(p.position.z) && Finite(p.rotation.x) && Finite(p.rotation.y) &&
        Finite(p.rotation.z) && Finite(p.rotation.w) && Quaternion.Dot(p.rotation, p.rotation) > 1e-8f;

    public static Pose SdkExtrinsicsToUnityCamera(Pose sdkCameraInHead) => new Pose(
        sdkCameraInHead.position, (sdkCameraInHead.rotation * SdkFromUnityCamera).normalized);

    public bool SetCameraExtrinsics(bool valid, Pose sdkCameraInHead)
    {
        CameraExtrinsicsValid = valid && ValidPose(sdkCameraInHead);
        if (CameraExtrinsicsValid)
            cameraInHead = SdkExtrinsicsToUnityCamera(sdkCameraInHead);
        return CameraExtrinsicsValid;
    }

    public static Pose Compose(Pose parent, Pose local) => new Pose(
        parent.position + parent.rotation * local.position, parent.rotation * local.rotation);

    public static Pose RelativeTo(Pose parent, Pose world) => new Pose(
        Quaternion.Inverse(parent.rotation) * (world.position - parent.position),
        Quaternion.Inverse(parent.rotation) * world.rotation);

    public static Pose CameraFluToOptical(Pose flu) => new Pose(
        new Vector3(-flu.position.y, -flu.position.z, flu.position.x), OpticalFromFlu * flu.rotation);

    public void WriteFrame(int index, long tNs, int epoch, Pose head, bool headValid,
        Pose[] leftRaw, Pose[] rightRaw, bool[] leftValid, bool[] rightValid,
        long leftTrackerId, long rightTrackerId, EgoWristFusion.Result leftFused, EgoWristFusion.Result rightFused)
    {
        bool cameraValid = headValid && ValidPose(head) && CameraExtrinsicsValid;
        Pose worldCamera = cameraValid ? Compose(head, cameraInHead) : default;
        var cameraRow = new StringBuilder();
        cameraRow.Append(index).Append(',').Append(tNs).Append(',').Append(epoch).Append(',')
            .Append(cameraValid ? 1 : 0).Append(",pico_tracking_flu,pico_rgb_left_flu");
        AppendPose(cameraRow, cameraValid, cameraValid ? EgoRosCaptureWriter.PoseToFlu(worldCamera) : default);
        cameraPoses.WriteLine(cameraRow);
        WriteWrist(index, tNs, epoch, "left", "pico_raw", leftRaw[1], leftValid[1],
            "pico_raw", 0, false, cameraValid, worldCamera);
        WriteWrist(index, tNs, epoch, "right", "pico_raw", rightRaw[1], rightValid[1],
            "pico_raw", 0, false, cameraValid, worldCamera);
        WriteWrist(index, tNs, epoch, "left", "fused", leftFused.joints[1], leftFused.jointValid[1],
            leftFused.source, leftTrackerId, leftFused.calibrationFrozen, cameraValid, worldCamera);
        WriteWrist(index, tNs, epoch, "right", "fused", rightFused.joints[1], rightFused.jointValid[1],
            rightFused.source, rightTrackerId, rightFused.calibrationFrozen, cameraValid, worldCamera);
    }

    private void WriteWrist(int index, long ns, int epoch, string hand, string stream, Pose wrist,
        bool valid, string source, long trackerId, bool frozen, bool cameraValid, Pose worldCamera)
    {
        valid = valid && ValidPose(wrist);
        WriteRow(tracking, index, ns, epoch, hand, stream, "pico_tracking_flu", valid,
            source, trackerId, frozen, valid ? EgoRosCaptureWriter.PoseToFlu(wrist) : default);
        bool relativeValid = valid && cameraValid;
        Pose relativeFlu = relativeValid ? EgoRosCaptureWriter.PoseToFlu(RelativeTo(worldCamera, wrist)) : default;
        WriteRow(camera, index, ns, epoch, hand, stream, "pico_rgb_left_flu", relativeValid,
            source, trackerId, frozen, relativeFlu);
        WriteRow(optical, index, ns, epoch, hand, stream, "pico_rgb_left_optical", relativeValid,
            source, trackerId, frozen, relativeValid ? CameraFluToOptical(relativeFlu) : default);
    }

    private static void WriteRow(StreamWriter writer, int index, long ns, int epoch, string hand,
        string stream, string frame, bool valid, string source, long trackerId, bool frozen, Pose pose)
    {
        var row = new StringBuilder(256);
        row.Append(index).Append(',').Append(ns).Append(',').Append(epoch).Append(',').Append(hand)
            .Append(',').Append(stream).Append(',').Append(frame).Append(',').Append(hand)
            .Append("_wrist_sdk_flu,").Append(valid ? 1 : 0).Append(',').Append(source)
            .Append(',').Append(trackerId).Append(',').Append(frozen ? 1 : 0);
        AppendPose(row, valid, pose);
        writer.WriteLine(row);
    }

    private static void AppendPose(StringBuilder row, bool valid, Pose pose)
    {
        if (!valid) { row.Append(",NaN,NaN,NaN,NaN,NaN,NaN,NaN"); return; }
        Quaternion q = pose.rotation.normalized;
        foreach (float x in new[] { pose.position.x, pose.position.y, pose.position.z, q.x, q.y, q.z, q.w })
            row.Append(',').Append(x.ToString("R", C));
    }

    public void Flush() { tracking?.Flush(); camera?.Flush(); optical?.Flush(); cameraPoses?.Flush(); }
    public void Dispose() { tracking?.Dispose(); camera?.Dispose(); optical?.Dispose(); cameraPoses?.Dispose(); }
}
