"""Small PyAV-based stream muxer for yt-dlp's FFmpegMerger calls.

This is intentionally not a general FFmpeg replacement. It supports stream-copy
muxing only; media conversion is handled directly by features.convert_file().
"""
from __future__ import annotations
import heapq
import os
import sys
import traceback


def _version():
    if os.path.basename(sys.argv[0]).lower().startswith("ffprobe"):
        print("ffprobe version 7.1.1 PIXORA PyAV stream probe")
    else:
        print("ffmpeg version 7.1.1 PIXORA PyAV mux shim")
        print("Copyright (c) PIXORA; uses FFmpeg libraries through PyAV")
    return 0


def _inputs(args):
    paths=[]; i=0
    while i < len(args):
        if args[i] == "-i" and i+1 < len(args):
            paths.append(args[i+1]); i += 2
        else: i += 1
    return paths


def _output(args, input_paths):
    skip_next={"-i","-loglevel","-c","-c:v","-c:a","-codec","-codec:v","-codec:a","-map","-f","-movflags","-metadata","-disposition"}
    candidates=[]; i=0
    while i < len(args):
        arg=args[i]
        if arg in skip_next: i += 2; continue
        if arg in ("-y","-n","-hide_banner","-nostdin","-copyts","-start_at_zero","-shortest") or arg.startswith("-"):
            i += 1; continue
        if arg not in input_paths: candidates.append(arg)
        i += 1
    return candidates[-1] if candidates else None


def _packets(container, source_stream, output_stream):
    for packet in container.demux(source_stream):
        if packet.dts is None: continue
        packet.stream = output_stream
        yield packet


def mux(args):
    import av
    paths=_inputs(args)
    if not paths: raise RuntimeError("No input media was supplied to the stream muxer.")
    output_path=_output(args, paths)
    if not output_path: raise RuntimeError("No output path was supplied to the stream muxer.")
    containers=[av.open(path) for path in paths]
    out=None
    try:
        streams=[]
        selected_video=selected_audio=False
        for container in containers:
            for stream in container.streams:
                if stream.type=="video" and not selected_video:
                    streams.append((container,stream)); selected_video=True
                elif stream.type=="audio" and not selected_audio:
                    streams.append((container,stream)); selected_audio=True
        if not streams: raise RuntimeError("No audio or video streams were found.")
        out=av.open(output_path,"w")
        packet_iters=[]
        for container,source_stream in streams:
            output_stream=out.add_stream_from_template(source_stream)
            packet_iters.append(_packets(container,source_stream,output_stream))
        merged=heapq.merge(*packet_iters,key=lambda p:float(p.dts*p.time_base) if p.dts is not None and p.time_base else 0)
        for packet in merged: out.mux(packet)
    finally:
        if out is not None: out.close()
        for container in containers: container.close()
    return 0


def main():
    args=sys.argv[1:]
    if not args or "-version" in args or "--version" in args or "-h" in args or "-help" in args:
        return _version()
    try: return mux(args)
    except Exception as exc:
        print(f"PIXORA stream muxer: {exc}",file=sys.stderr)
        if os.getenv("PIXORA_FFMPEG_DEBUG"): traceback.print_exc()
        return 1


if __name__=="__main__": sys.exit(main())
