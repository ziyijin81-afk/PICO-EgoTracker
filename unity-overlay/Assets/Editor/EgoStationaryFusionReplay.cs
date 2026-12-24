using System;
using System.IO;
using System.Globalization;
using System.Collections.Generic;
using System.Text;
using UnityEngine;

public static class EgoStationaryFusionReplay
{
    [Serializable] private sealed class Summary
    {
        public string source_directory, output_directory;
        public int processing_build_code = EgoMacBridge.BuildCode;
        public string processing = "Offline replay of saved raw poses/Tracker reads through stationary-compatible bilateral pairing and fusion; no new recording";
        public int frames, left_fused_frames, right_fused_frames;
        public long left_tracker_id, right_tracker_id;
    }
    private static readonly CultureInfo C = CultureInfo.InvariantCulture;
    public static void RunFromCommandLine()
    {
        string[] args=Environment.GetCommandLineArgs();
        int a=Array.IndexOf(args,"-egoStationaryReplayRoot"),b=Array.IndexOf(args,"-egoStationaryReplayOutput");
        if(a<0)return;
        if(a+1>=args.Length || b<0 || b+1>=args.Length)throw new Exception("Stationary replay paths missing");
        foreach(string name in new[]{"L001","L002"})
            Replay(Path.Combine(args[a+1],name),Path.Combine(args[b+1],name));
    }
    private static void Replay(string input,string output)
    {
        if(Directory.Exists(output))throw new Exception("Refusing to overwrite replay output: "+output);
        Directory.CreateDirectory(output);
        var metadata=JsonUtility.FromJson<EgoCaptureDataWriter.SessionMetadata>(File.ReadAllText(Path.Combine(input,"metadata.json")));
        var calibration=JsonUtility.FromJson<EgoCaptureDataWriter.CameraCalibration>(File.ReadAllText(Path.Combine(input,"camera_calibration.json")));
        foreach(string name in metadata.files)
        {
            if(name.StartsWith("ros/") || name=="poses_fused.txt" || name.StartsWith("fusion_status") ||
               name=="joint_validity.txt" || name=="metadata.json" || name=="log.txt")continue;
            string destination=Path.Combine(output,name);Directory.CreateDirectory(Path.GetDirectoryName(destination));
            File.Copy(Path.Combine(input,name),destination);
        }
        File.Copy(Path.Combine(input,"metadata.json"),Path.Combine(output,"source_metadata.json"));
        File.Copy(Path.Combine(input,"log.txt"),Path.Combine(output,"source_log.txt"));
        string[][] raw=Read(input,"poses.txt"),validity=Read(input,"joint_validity.txt"),clocks=Read(input,"pose_timestamps.txt"),tracking=Read(input,"tracking_status.txt");
        if(raw.Length!=validity.Length || raw.Length!=clocks.Length || raw.Length!=tracking.Length)throw new Exception("Replay streams not aligned");
        var trackerRows=new Dictionary<int,List<string[]>>();
        foreach(var row in Read(input,"tracker.txt"))
        {
            int index=int.Parse(row[0]);
            if(!trackerRows.TryGetValue(index,out List<string[]> rows))trackerRows[index]=rows=new List<string[]>();
            rows.Add(row);
        }
        var pairing=new EgoBilateralTrackerPairing();var left=new EgoWristFusion();var right=new EgoWristFusion();
        var summary=new Summary{source_directory=Path.GetFullPath(input),output_directory=Path.GetFullPath(output),frames=raw.Length};
        using(var ros=new EgoRosCaptureWriter(output))
        using(var eef=new EgoEefCaptureWriter(output))
        using(var poses=new StreamWriter(Path.Combine(output,"poses_fused.txt")))
        using(var ls=new StreamWriter(Path.Combine(output,"fusion_status_left.txt")))
        using(var rs=new StreamWriter(Path.Combine(output,"fusion_status.txt")))
        using(var masks=new StreamWriter(Path.Combine(output,"joint_validity.txt")))
        {
            if(!eef.SetCameraExtrinsics(calibration.extrinsics_valid,new Pose(calibration.sdk_extrinsics_position,calibration.sdk_extrinsics_rotation)))
                throw new Exception("Recorded camera extrinsics invalid");
            poses.WriteLine("# Reprocessed bilateral fusion build "+EgoMacBridge.BuildCode+"; raw input unchanged; xyz xyzw Unity tracking");
            ls.WriteLine("# pose_idx t_ms source tracker_id tracker_api_valid tracker_position_fresh pico_tracked valid_pico_joints calibration_samples hand_orientation_observed offset_xyz calibration_frozen tracker_to_wrist_xyzw");
            rs.WriteLine("# same columns as fusion_status_left.txt");
            foreach(string line in File.ReadLines(Path.Combine(input,"joint_validity.txt")))if(line.StartsWith("#"))masks.WriteLine(line);
            for(int i=0;i<raw.Length;i++)
            {
                int index=int.Parse(raw[i][0]);long ms=long.Parse(raw[i][1]);double seconds=ms/1000.0;
                Pose head=PoseAt(raw[i],2);Pose[] lj=Hand(raw[i],9),rj=Hand(raw[i],191);
                bool[] lv=Mask(validity[i][7]),rv=Mask(validity[i][8]);
                bool lt=tracking[i][3]=="1",rt=tracking[i][6]=="1";
                var trackers=new Dictionary<long,Pose>();
                if(trackerRows.TryGetValue(index,out List<string[]> rows))foreach(var row in rows)
                {
                    long id=long.Parse(row[2]);int result=int.Parse(row[3]);bool valid=row[4]=="1";
                    Pose p=PoseAt(row,5);if(result==0 && valid)trackers[id]=p;
                    ros.WriteTracker(index,ms,id,result,valid,p);
                }
                pairing.Process(seconds,lt && lv[1],lj[1].position,rt && rv[1],rj[1].position,trackers);
                long lid=pairing.Left.SelectedId,rid=pairing.Right.SelectedId;
                Pose lp=default,rp=default;
                bool lvalid=lid!=0 && trackers.TryGetValue(lid,out lp),rvalid=rid!=0 && trackers.TryGetValue(rid,out rp);
                var lf=left.Process(seconds,lvalid,lp,lt,lj,lv);var rf=right.Process(seconds,rvalid,rp,rt,rj,rv);
                if(lf.source=="tracker_root_pico_fingers")summary.left_fused_frames++;
                if(rf.source=="tracker_root_pico_fingers")summary.right_fused_frames++;
                summary.left_tracker_id=lid;summary.right_tracker_id=rid;
                var line=new StringBuilder();line.Append(index).Append(' ').Append(ms);Append(line,head);
                foreach(Pose p in lf.joints)Append(line,p);foreach(Pose p in rf.joints)Append(line,p);poses.WriteLine(line);
                Status(ls,index,ms,lid,lf);Status(rs,index,ms,rid,rf);
                ros.WriteHands(index,ms,head,lj,rj,lid,rid,lf,rf);
                eef.WriteFrame(index,long.Parse(clocks[i][1]),int.Parse(clocks[i][5]),head,
                    validity[i][2]=="1" && validity[i][3]=="1" && validity[i][5]=="1",lj,rj,lv,rv,lid,rid,lf,rf);
                string[] v=(string[])validity[i].Clone();v[9]=EgoCaptureDataWriter.ValidMask(lf.jointValid).ToString();v[10]=EgoCaptureDataWriter.ValidMask(rf.jointValid).ToString();
                masks.WriteLine(string.Join(" ",v));
            }
        }
        metadata.left_tracker_id=summary.left_tracker_id;metadata.right_tracker_id=summary.right_tracker_id;
        metadata.left_fused_frames=summary.left_fused_frames;metadata.right_fused_frames=summary.right_fused_frames;
        var files=new List<string>(metadata.files);files.Add("source_metadata.json");files.Add("source_log.txt");files.Add("reprocessing.json");metadata.files=files.ToArray();
        File.WriteAllText(Path.Combine(output,"metadata.json"),JsonUtility.ToJson(metadata,true));
        File.WriteAllText(Path.Combine(output,"reprocessing.json"),JsonUtility.ToJson(summary,true));
        File.WriteAllText(Path.Combine(output,"log.txt"),"Offline stationary-compatible replay; source capture log is source_log.txt\n"+
            "Frames="+summary.frames+" left_fused="+summary.left_fused_frames+" right_fused="+summary.right_fused_frames+"\n");
        Debug.Log("EGO_STATIONARY_REPLAY_PASS "+Path.GetFileName(input)+" frames="+summary.frames+
            " left_fused="+summary.left_fused_frames+" right_fused="+summary.right_fused_frames+" output="+output);
    }
    private static string[][] Read(string root,string name)
    {
        var result=new List<string[]>();foreach(string l in File.ReadLines(Path.Combine(root,name)))
            if(!string.IsNullOrWhiteSpace(l) && !l.StartsWith("#"))result.Add(l.Split((char[])null,StringSplitOptions.RemoveEmptyEntries));
        return result.ToArray();
    }
    private static float F(string s)=>float.Parse(s,C);
    private static Pose PoseAt(string[] r,int i)=>new Pose(new Vector3(F(r[i]),F(r[i+1]),F(r[i+2])),new Quaternion(F(r[i+3]),F(r[i+4]),F(r[i+5]),F(r[i+6])));
    private static Pose[] Hand(string[] r,int i){var a=new Pose[26];for(int j=0;j<26;j++)a[j]=PoseAt(r,i+j*7);return a;}
    private static bool[] Mask(string s){uint v=uint.Parse(s);var a=new bool[26];for(int i=0;i<26;i++)a[i]=(v&(1u<<i))!=0;return a;}
    private static void Append(StringBuilder b,Pose p){foreach(float v in new[]{p.position.x,p.position.y,p.position.z,p.rotation.x,p.rotation.y,p.rotation.z,p.rotation.w})b.Append(' ').Append(v.ToString("R",C));}
    private static void Status(StreamWriter w,int i,long ms,long id,EgoWristFusion.Result r)
    {
        var b=new StringBuilder();b.Append(i).Append(' ').Append(ms).Append(' ').Append(r.source).Append(' ').Append(id)
            .Append(' ').Append(r.trackerApiValid?1:0).Append(' ').Append(r.trackerPositionFresh?1:0)
            .Append(' ').Append(r.handTracked?1:0).Append(' ').Append(r.validJointCount).Append(' ').Append(r.calibrationSamples)
            .Append(' ').Append(r.handOrientationObserved?1:0);
        foreach(float f in new[]{r.trackerLocalWristOffset.x,r.trackerLocalWristOffset.y,r.trackerLocalWristOffset.z})b.Append(' ').Append(f.ToString("R",C));
        b.Append(' ').Append(r.calibrationFrozen?1:0);
        foreach(float f in new[]{r.trackerToWristRotation.x,r.trackerToWristRotation.y,r.trackerToWristRotation.z,r.trackerToWristRotation.w})b.Append(' ').Append(f.ToString("R",C));
        w.WriteLine(b);
    }
}
