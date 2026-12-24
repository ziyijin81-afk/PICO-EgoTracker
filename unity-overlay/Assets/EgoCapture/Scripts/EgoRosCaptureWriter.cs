using System;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEngine;

// Re-express both parent and child axes in Forward/Left/Up (ROS REP-103).
// The origin remains PICO's tracking origin; it is not a robot base alignment.
public sealed class EgoRosCaptureWriter : IDisposable
{
    [Serializable] private sealed class Coordinates
    {
        public string schema_version = "pico_capture_ros/1.0";
        public string frame_id = "pico_tracking_flu";
        public string axis_convention = "right-handed; +x forward, +y left, +z up";
        public string origin = "same PICO runtime tracking origin as the original Unity data";
        public string position_unit = "m";
        public string quaternion_order = "x y z w";
        public string unity_to_flu_position = "(x,y,z) -> (z,-x,y)";
        public string unity_to_flu_quaternion = "(qx,qy,qz,qw) -> (-qz,qx,-qy,qw)";
        public string rotation_conversion = "R_flu = C * R_unity * inverse(C), C=[[0,0,1],[-1,0,0],[0,1,0]]; both parent and joint-local axes use this basis change";
        public string joint_frames = "PICO joint-local frames re-expressed in FLU; no anatomical or robot URDF joint retargeting";
        public string session_metadata = "../metadata.json";
        public string validity = "../joint_validity.txt";
        public string timestamps = "../pose_timestamps.txt";
        public string video = "../internal.mp4";
        public string camera_parameters = "../camera_calibration.json; EEF/camera frame definitions in eef_coordinates.json";
        public string origin_epochs = "../events.jsonl; same origin_epoch values as the source streams";
    }

    private static readonly CultureInfo C = CultureInfo.InvariantCulture;
    private readonly StreamWriter poses, fused, trackers, leftStatus, rightStatus;

    public static Vector3 PositionToFlu(Vector3 p) => new Vector3(p.z, -p.x, p.y);
    public static Quaternion RotationToFlu(Quaternion q) => new Quaternion(-q.z, q.x, -q.y, q.w);
    public static Pose PoseToFlu(Pose p) => new Pose(PositionToFlu(p.position), RotationToFlu(p.rotation));

    public EgoRosCaptureWriter(string sessionDirectory)
    {
        string directory = Path.Combine(sessionDirectory, "ros");
        Directory.CreateDirectory(directory);
        try
        {
            poses = Open(directory, "poses.txt");
            fused = Open(directory, "poses_fused.txt");
            trackers = Open(directory, "tracker.txt");
            leftStatus = Open(directory, "fusion_status_left.txt");
            rightStatus = Open(directory, "fusion_status.txt");
            const string poseHeader = "# idx t_ms head[7] left[26,7] right[26,7]; xyz + xyzw; OpenXR joint order; frame_id=pico_tracking_flu; metres; axes forward/left/up";
            poses.WriteLine(poseHeader);
            fused.WriteLine(poseHeader);
            trackers.WriteLine("# pose_idx t_ms tracker_id result valid x y z qx qy qz qw; frame_id=pico_tracking_flu");
            const string statusHeader = "# pose_idx t_ms source tracker_id tracker_api_valid tracker_position_fresh pico_tracked valid_pico_joints calibration_samples hand_orientation_observed offset_x_m offset_y_m offset_z_m calibration_frozen tracker_to_wrist_qx tracker_to_wrist_qy tracker_to_wrist_qz tracker_to_wrist_qw; tracker-local axes re-expressed in FLU";
            leftStatus.WriteLine(statusHeader);
            rightStatus.WriteLine(statusHeader);
            File.WriteAllText(Path.Combine(directory, "coordinates.json"),
                JsonUtility.ToJson(new Coordinates(), true), new UTF8Encoding(false));
        }
        catch { Dispose(); throw; }
    }

    private static StreamWriter Open(string directory, string name) =>
        new StreamWriter(Path.Combine(directory, name), false, new UTF8Encoding(false), 65536);

    private static void AppendPose(StringBuilder row, Pose unityPose)
    {
        Pose p = PoseToFlu(unityPose);
        row.Append(' ').Append(p.position.x.ToString("R", C))
            .Append(' ').Append(p.position.y.ToString("R", C))
            .Append(' ').Append(p.position.z.ToString("R", C))
            .Append(' ').Append(p.rotation.x.ToString("R", C))
            .Append(' ').Append(p.rotation.y.ToString("R", C))
            .Append(' ').Append(p.rotation.z.ToString("R", C))
            .Append(' ').Append(p.rotation.w.ToString("R", C));
    }

    private static void WriteHandFrame(StreamWriter writer, int index, long tMs, Pose head,
        Pose[] left, Pose[] right)
    {
        var row = new StringBuilder(4096);
        row.Append(index).Append(' ').Append(tMs);
        AppendPose(row, head);
        foreach (Pose joint in left) AppendPose(row, joint);
        foreach (Pose joint in right) AppendPose(row, joint);
        writer.WriteLine(row);
    }

    public void WriteHands(int index, long tMs, Pose head, Pose[] left, Pose[] right,
        long leftId, long rightId, EgoWristFusion.Result leftFused, EgoWristFusion.Result rightFused)
    {
        WriteHandFrame(poses, index, tMs, head, left, right);
        WriteHandFrame(fused, index, tMs, head, leftFused.joints, rightFused.joints);
        WriteStatus(leftStatus, index, tMs, leftId, leftFused);
        WriteStatus(rightStatus, index, tMs, rightId, rightFused);
    }

    public void WriteTracker(int index, long tMs, long id, int result, bool valid, Pose unityPose)
    {
        var row = new StringBuilder(160);
        row.Append(index).Append(' ').Append(tMs).Append(' ').Append(id).Append(' ')
            .Append(result).Append(' ').Append(valid ? 1 : 0);
        AppendPose(row, unityPose);
        trackers.WriteLine(row);
    }

    private static void WriteStatus(StreamWriter writer, int index, long tMs, long id,
        EgoWristFusion.Result result)
    {
        Vector3 offset = PositionToFlu(result.trackerLocalWristOffset);
        Quaternion rotation = RotationToFlu(result.trackerToWristRotation);
        writer.WriteLine(index + " " + tMs + " " + result.source + " " + id + " " +
            (result.trackerApiValid ? 1 : 0) + " " + (result.trackerPositionFresh ? 1 : 0) + " " +
            (result.handTracked ? 1 : 0) + " " + result.validJointCount + " " +
            result.calibrationSamples + " " + (result.handOrientationObserved ? 1 : 0) + " " +
            offset.x.ToString("R", C) + " " + offset.y.ToString("R", C) + " " +
            offset.z.ToString("R", C) + " " + (result.calibrationFrozen ? 1 : 0) + " " +
            rotation.x.ToString("R", C) + " " + rotation.y.ToString("R", C) + " " +
            rotation.z.ToString("R", C) + " " + rotation.w.ToString("R", C));
    }

    public void Flush()
    {
        poses?.Flush(); fused?.Flush(); trackers?.Flush(); leftStatus?.Flush(); rightStatus?.Flush();
    }

    public void Dispose()
    {
        poses?.Dispose(); fused?.Dispose(); trackers?.Dispose(); leftStatus?.Dispose(); rightStatus?.Dispose();
    }
}
