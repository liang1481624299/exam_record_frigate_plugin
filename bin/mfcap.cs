// Windows Media Foundation 采集桥（Windows 10/11，.NET Framework csc 动态编译，无需额外安装）。
// 用途：部分 USB 摄像头（如 DEMO1）在 FFmpeg DirectShow 下报 RenderStream/BindToObject 错误，
// 但 Windows 媒体捕获栈可以正常打开。本程序把摄像头 NV12 帧写到 stdout，由 FFmpeg 读取后
// 继续编码并推送到 MediaMTX（RTSP），保持 摄像头 -> MediaMTX -> Frigate 链路不变。
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading;
using Windows.Foundation;
using Windows.Media.Capture;
using Windows.Media.Capture.Frames;
using Windows.Media.MediaProperties;
using Windows.Devices.Enumeration;
using Windows.Storage.Streams;

class MfCap
{
    static T WaitOp<T>(IAsyncOperation<T> op)
    {
        while (op.Status == AsyncStatus.Started) Thread.Sleep(5);
        if (op.Status == AsyncStatus.Completed) return op.GetResults();
        throw new Exception("async operation failed: " + op.Status);
    }

    static void WaitAction(IAsyncAction op)
    {
        while (op.Status == AsyncStatus.Started) Thread.Sleep(5);
        if (op.Status != AsyncStatus.Completed) throw new Exception("async action failed: " + op.Status);
    }

    static string Arg(string[] args, string name)
    {
        for (int i = 0; i < args.Length - 1; i++)
            if (args[i] == name) return args[i + 1];
        return null;
    }

    static bool HasFlag(string[] args, string name)
    {
        return args.Any(a => a == name);
    }

    class Pick
    {
        public MediaCapture Capture;
        public MediaFrameSource Source;
        public string FriendlyName;
        public int Width;
        public int Height;
        public string SourceSubtype;
    }

    static Pick Open(string[] args)
    {
        string want = Arg(args, "--device") ?? "";
        int reqW = 0, reqH = 0;
        int.TryParse(Arg(args, "--width") ?? "0", out reqW);
        int.TryParse(Arg(args, "--height") ?? "0", out reqH);

        var devs = WaitOp(DeviceInformation.FindAllAsync(DeviceClass.VideoCapture));
        DeviceInformation dev = devs.FirstOrDefault(d => d.Name == want);
        if (dev == null)
        {
            string wt = want.Trim();
            dev = devs.FirstOrDefault(d => d.Name.Trim() == wt);
        }
        if (dev == null) throw new Exception("device not found: " + want);

        var settings = new MediaCaptureInitializationSettings
        {
            VideoDeviceId = dev.Id,
            StreamingCaptureMode = StreamingCaptureMode.Video,
            MemoryPreference = MediaCaptureMemoryPreference.Cpu
        };
        var cap = new MediaCapture();
        WaitAction(cap.InitializeAsync(settings));

        MediaFrameSource bestSrc = null;
        MediaFrameFormat bestFmt = null;
        int bestScore = int.MaxValue;
        string bestFriendly = dev.Name;
        foreach (var kv in cap.FrameSources)
        {
            var src = kv.Value;
            if (src.Info.SourceKind != MediaFrameSourceKind.Color) continue;
            var formats = src.SupportedFormats;
            if (formats == null || formats.Count == 0) continue;
            foreach (var f in formats)
            {
                if (f.VideoFormat == null) continue;
                int w = (int)f.VideoFormat.Width;
                int h = (int)f.VideoFormat.Height;
                if (w <= 0 || h <= 0) continue;
                int score = 0;
                if (reqW > 0 && reqH > 0)
                {
                    if (w == reqW && h == reqH) score = 0;
                    else score = 10000 + Math.Abs(w - reqW) + Math.Abs(h - reqH) * 2;
                }
                // 优先使用设备原生 MJPG 格式（MediaFrameReader 会输出 NV12），带宽更省
                if (string.Equals(f.Subtype, "MJPG", StringComparison.OrdinalIgnoreCase)) score -= 10;
                if (score < bestScore)
                {
                    bestScore = score;
                    bestSrc = src;
                    bestFmt = f;
                    bestFriendly = kv.Key;
                }
            }
        }
        if (bestSrc == null || bestFmt == null) throw new Exception("no color video frame source found");

        WaitAction(bestSrc.SetFormatAsync(bestFmt));
        var cur = bestSrc.CurrentFormat;
        if (cur == null || cur.VideoFormat == null) throw new Exception("camera format unavailable");
        var pick = new Pick();
        pick.Capture = cap;
        pick.Source = bestSrc;
        pick.FriendlyName = bestFriendly;
        pick.Width = (int)cur.VideoFormat.Width;
        pick.Height = (int)cur.VideoFormat.Height;
        pick.SourceSubtype = cur.Subtype;
        return pick;
    }

    static int RunList()
    {
        var devs = WaitOp(DeviceInformation.FindAllAsync(DeviceClass.VideoCapture));
        foreach (var d in devs)
        {
            byte[] b = System.Text.Encoding.UTF8.GetBytes("MFDEV\t" + d.Name + "\n");
            var o = Console.OpenStandardOutput();
            o.Write(b, 0, b.Length);
        }
        return 0;
    }

    static int Run(string[] args)
    {
        if (HasFlag(args, "--list")) return RunList();
        Pick pick = null;
        MediaCapture cap = null;
        MediaFrameReader reader = null;
        try
        {
            pick = Open(args);
            cap = pick.Capture;
            if (HasFlag(args, "--probe"))
            {
                byte[] b = System.Text.Encoding.UTF8.GetBytes("MFSIZE " + pick.Width + " " + pick.Height + "\n");
                Console.OpenStandardOutput().Write(b, 0, b.Length);
                cap.Dispose();
                return 0;
            }
            // 实际采集只打开设备一次：把最终选定的尺寸先写给上层，供 FFmpeg 构造 rawvideo 输入。
            Console.Error.WriteLine("MFSIZE " + pick.Width + " " + pick.Height);
            Console.Error.Flush();
            Console.Error.WriteLine("mfcap: opened " + pick.FriendlyName.Trim() + " " + pick.Width + "x" + pick.Height + " src=" + pick.SourceSubtype);
            Console.Error.Flush();

            reader = WaitOp(cap.CreateFrameReaderAsync(pick.Source));
            var stdout = Console.OpenStandardOutput();
            long lastTicks = -1;
            bool sawFrame = false;
            string cbErr = null;
            int frameBusy = 0; int evCount=0, nullCount=0, sameCount=0, writeCount=0, skipBusy=0, dropCount=0;
            var lastFrame = System.Diagnostics.Stopwatch.StartNew();
            // 取帧回调和 stdout 写入解耦：下游 FFmpeg 输入队列偶发阻塞时，
            // 回调里直接 stdout.Write 会阻塞 Media Foundation 线程并让上层误判“摄像头无帧”退出。
            // 这里用固定数量的缓冲区和写线程，队列满时丢帧但不阻塞取帧。
            const int QCAP = 32;
            var qLock = new object();
            var freeBufs = new Queue<byte[]>();
            var readyBufs = new Queue<byte[]>();
            bool writerDone = false;
            var writer = new Thread(() =>
            {
                while (true)
                {
                    byte[] wb = null;
                    lock (qLock)
                    {
                        while (readyBufs.Count == 0 && !writerDone) Monitor.Wait(qLock);
                        if (readyBufs.Count == 0 && writerDone) break;
                        wb = readyBufs.Dequeue();
                    }
                    try
                    {
                        stdout.Write(wb, 0, wb.Length);
                        stdout.Flush();
                        Interlocked.Increment(ref writeCount);
                    }
                    catch (IOException)
                    {
                        lock (qLock) { cbErr = "__eof__"; writerDone = true; Monitor.PulseAll(qLock); }
                        break;
                    }
                    catch (Exception ex)
                    {
                        lock (qLock) { cbErr = ex.Message; writerDone = true; Monitor.PulseAll(qLock); }
                        break;
                    }
                    lock (qLock) { freeBufs.Enqueue(wb); }
                }
            });
            writer.IsBackground = true;
            writer.Start();
            reader.FrameArrived += (sender, evArgs) =>
            {
                // 上一次取帧尚未结束时，不能再并发调用 TryAcquireLatestFrame（会导致底层访问冲突崩溃）
                Interlocked.Increment(ref evCount); if (Interlocked.CompareExchange(ref frameBusy, 1, 0) != 0) { Interlocked.Increment(ref skipBusy); return; }
                try
                {
                    using (var frame = sender.TryAcquireLatestFrame())
                    {
                        if (frame == null) { Interlocked.Increment(ref nullCount); return; }
                        long ticks = frame.SystemRelativeTime.HasValue ? frame.SystemRelativeTime.Value.Ticks : DateTime.UtcNow.Ticks;
                        if (ticks == lastTicks) { Interlocked.Increment(ref sameCount); return; }
                        lastTicks = ticks;
                        var bmf = frame.BufferMediaFrame;
                        if (bmf == null || bmf.Buffer == null) return;
                        var fmt = frame.Format;
                        if (fmt == null || !string.Equals(fmt.Subtype, "NV12", StringComparison.OrdinalIgnoreCase))
                            throw new Exception("unexpected frame format: " + (fmt == null ? "null" : fmt.Subtype));
                        int len = (int)bmf.Buffer.Length;
                        int expect = pick.Width * pick.Height * 3 / 2;
                        if (len != expect)
                            throw new Exception("unexpected NV12 frame length " + len + " (expected " + expect + ")");
                        sawFrame = true;
                        lastFrame.Restart();
                        byte[] buf = null;
                        lock (qLock)
                        {
                            if (freeBufs.Count > 0)
                            {
                                buf = freeBufs.Dequeue();
                                if (buf.Length != len) buf = new byte[len];
                            }
                            else if (readyBufs.Count < QCAP)
                            {
                                buf = new byte[len];
                            }
                            else
                            {
                                Interlocked.Increment(ref dropCount);
                                return;
                            }
                            using (var dr = DataReader.FromBuffer(bmf.Buffer))
                            {
                                dr.ReadBytes(buf);
                            }
                            readyBufs.Enqueue(buf);
                            Monitor.Pulse(qLock);
                        }
                    }
                }
                catch (IOException)
                {
                    // 下游 FFmpeg 退出（管道已关闭），正常结束
                    lock (qLock) { cbErr = "__eof__"; writerDone = true; Monitor.PulseAll(qLock); }
                }
                catch (Exception ex)
                {
                    lock (qLock) { cbErr = ex.Message; writerDone = true; Monitor.PulseAll(qLock); }
                }
                finally
                {
                    Interlocked.Exchange(ref frameBusy, 0);
                }
            };
            var st = WaitOp(reader.StartAsync());
            if (st != MediaFrameReaderStartStatus.Success)
                throw new Exception("frame reader start failed: " + st);
            while (true)
            {
                Thread.Sleep(50);
                string errNow;
                lock (qLock) { errNow = cbErr; }
                if (errNow != null)
                {
                    if (errNow == "__eof__") break;
                    throw new Exception(errNow);
                }
                if ((!sawFrame && lastFrame.ElapsedMilliseconds > 15000) ||
                    (sawFrame && lastFrame.ElapsedMilliseconds > 10000))
                    throw new Exception("timeout waiting for camera frame (ev=" + evCount + " null=" + nullCount + " same=" + sameCount + " write=" + writeCount + " drop=" + dropCount + " busy=" + skipBusy + ")");
            }
            lock (qLock) { writerDone = true; Monitor.PulseAll(qLock); }
            writer.Join(500);
            WaitAction(reader.StopAsync());
            cap.Dispose();
            return 0;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine("mfcap error: " + ex.Message);
            try { if (reader != null) reader.Dispose(); } catch {}
            try { if (cap != null) cap.Dispose(); } catch {}
            return 2;
        }
    }

    static int Main(string[] args)
    {
        try
        {
            return Run(args);
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine("mfcap fatal: " + ex.Message);
            return 2;
        }
    }
}

