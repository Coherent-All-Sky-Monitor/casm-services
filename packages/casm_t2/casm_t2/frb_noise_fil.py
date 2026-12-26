"""Render dispersed Gaussian pulses and estimate S/N from live beam statistics."""

import argparse
import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

from casm_io.site import SiteValueMissing, site_path, site_value


def _w_string(fh, s: str):
    b = s.encode("ascii")
    fh.write(struct.pack("<i", len(b)))
    fh.write(b)


def _w_int(fh, key: str, val: int):
    _w_string(fh, key)
    fh.write(struct.pack("<i", int(val)))


def _w_double(fh, key: str, val: float):
    _w_string(fh, key)
    fh.write(struct.pack("<d", float(val)))


def _w_strval(fh, key: str, val: str):
    _w_string(fh, key)
    _w_string(fh, val)


def write_sigproc_header(fh, hdr: dict):
    _w_string(fh, "HEADER_START")
    _w_strval(fh, "rawdatafile", hdr.get("rawdatafile", ""))
    _w_strval(fh, "source_name", hdr.get("source_name", ""))
    _w_int(fh, "machine_id", hdr.get("machine_id", 0))
    _w_int(fh, "telescope_id", hdr.get("telescope_id", 0))
    _w_int(fh, "data_type", hdr.get("data_type", 1))
    _w_int(fh, "barycentric", hdr.get("barycentric", 0))
    _w_int(fh, "pulsarcentric", hdr.get("pulsarcentric", 0))
    _w_int(fh, "nbits", hdr["nbits"])
    _w_int(fh, "nifs", hdr.get("nifs", 1))
    _w_int(fh, "nchans", hdr["nchans"])
    _w_int(fh, "ibeam", hdr.get("ibeam", 1))
    _w_int(fh, "nbeams", hdr.get("nbeams", 1))
    _w_double(fh, "fch1", hdr["fch1"])
    _w_double(fh, "foff", hdr["foff"])
    _w_double(fh, "tsamp", hdr["tsamp"])
    _w_double(fh, "tstart", hdr.get("tstart", 0.0))
    _w_string(fh, "HEADER_END")


nchans = 3072
chan_bw_MHz = 0.03051757812
fch1_MHz = 484.375  # top-of-band frequency (channel 0), MHz
foff_MHz = -chan_bw_MHz  # negative => descending frequency
fref_MHz = fch1_MHz  # reference (arrives at middle here)
# Dispersion constant: t_delay(ms) = 4.148808 * DM * (1/nu^2 - 1/nu_ref^2), with nu in GHz
K_ms = 4.148808
fref_GHz = fref_MHz / 1000.0

nbits = 8
tsamp_s = 0.001048576

ch_idx = np.arange(nchans)
freq_MHz = fch1_MHz + ch_idx * foff_MHz
freq_GHz = freq_MHz / 1000.0
noise_mean = 128.0

# bf_proc_stat covers beams 0..1022 (what the GPU sees, post inj-merge);
# beam_stat covers beams 0..71 (pre inj-merge, beamformer output)
DEFAULT_CACHE_PATH = Path.home() / ".cache" / "casm_inj_snr" / "redis_stats.json"
DEFAULT_CACHE_TTL_S = 3600.0  # 1 h; noise drifts slowly with sky/RFI


def get_header(outfile: Path):
    return {
        "rawdatafile": outfile.name,
        "source_name": "gaussian_noise_plus_frb",
        "machine_id": 0,
        "telescope_id": 0,
        "data_type": 1,
        "fch1": fch1_MHz,
        "foff": foff_MHz,
        "nchans": nchans,
        "nbits": nbits,
        "tsamp": tsamp_s,
        "nifs": 1,
        "barycentric": 0,
        "pulsarcentric": 0,
        "tstart": 0.0,
        "ibeam": 1,
        "nbeams": 1,
    }


def make_config(
    input_type,
    input_fname,
    output_fname,
    base_config_fname,
    output_file,
    nbeam,
    injected_dm,
    injected_pulse_amp,
):

    with open(base_config_fname, "r") as f:
        for line in f.readlines():
            print(line.strip(), file=output_file)

    print(f"INPUT {input_type}", file=output_file)
    print(f"INPUT_PATH {input_fname}", file=output_file)
    print(f"OUTPUTPATH {output_fname}", file=output_file)
    print(f"NBEAM {nbeam}", file=output_file)
    print(f"INJECTED_DM {injected_dm}", file=output_file)
    print(f"INJECTED_PULSE_AMP {injected_pulse_amp}", file=output_file)
    output_file.flush()


def gen_filterbank(
    duration_samps=8192,
    noise_std=20.0,
    DM=100.0,  # pc cm^-3
    pulse_amp_counts=8.0,  # additive amplitude (rough per-sample SNR ~ pulse_amp / noise_std)
    pulse_sigma_ms=2.0,
    output_fname_base="./",
    with_noise=True,
) -> Path:

    duration_s = duration_samps * tsamp_s
    outfile = Path(output_fname_base)

    header = get_header(outfile)

    nsamp = int(round(duration_s / tsamp_s))

    # Per-channel arrival delay (ms) relative to reference (fref = fch1)
    delay_ms = K_ms * DM * (1.0 / (freq_GHz**2) - 1.0 / (fref_GHz**2))
    delay_samples = np.round(delay_ms / (tsamp_s * 1000.0)).astype(np.int64)  # integer sample offsets

    mid_sample = nsamp // 2
    t0_ch = mid_sample + delay_samples  # shape: (nchans,)

    sigma_samp = max(1.0, pulse_sigma_ms / (1000.0 * tsamp_s))  # ensure >= 1 sample
    halfwin = int(np.ceil(4.0 * sigma_samp))

    with open(outfile, "wb") as fh:
        write_sigproc_header(fh, header)

        rng = np.random.default_rng()
        chunk_nsamp = 4096
        for i0 in range(0, nsamp, chunk_nsamp):
            print(i0)
            n = min(chunk_nsamp, nsamp - i0)
            i1 = i0 + n - 1

            if with_noise:
                block = rng.normal(noise_mean, noise_std, size=(n, nchans)).round().astype(np.float32)
            else:
                block = np.zeros((n, nchans), dtype=np.float32)

            # channels whose pulse center falls within [i0-halfwin, i1+halfwin]
            mask = (t0_ch >= (i0 - halfwin)) & (t0_ch <= (i1 + halfwin))
            if np.any(mask):
                ch_sel = np.where(mask)[0]
                t0_sel = t0_ch[mask]  # centers for selected channels

                for j, ch in enumerate(ch_sel):
                    c0 = int(t0_sel[j])
                    abs_start = max(i0, c0 - halfwin)
                    abs_end = min(i1, c0 + halfwin)
                    if abs_start > abs_end:
                        continue

                    t_idx = np.arange(abs_start, abs_end + 1) - i0
                    # A * exp(-(t - c0)^2 / 2sigma^2)
                    g = pulse_amp_counts * np.exp(
                        -0.5 * ((i0 + t_idx - c0) / sigma_samp) ** 2, dtype=np.float64
                    )
                    block[t_idx, ch] += g.astype(np.float32)

            block = np.clip(block, 0, 255).astype(np.uint8, copy=False)
            fh.write(block.tobytes(order="C"))

    print(f"Wrote: {outfile} | nsamp={nsamp}, nchans={nchans}, tsamp={tsamp_s}s")
    print(
        f"FRB DM={DM} pc cm^-3, referenced to {fref_MHz:.3f} MHz, sigma={pulse_sigma_ms} ms, amp={pulse_amp_counts} counts"
    )

    return outfile


def parse_range_str(value):
    if ":" not in value:
        return [float(value)]

    split = value.split(":")
    assert len(split) == 3

    start = float(split[0])
    step = float(split[1])
    end = float(split[2])

    return np.arange(start, end, step)


def _redis_password() -> str:
    """The Redis password: redis_password_file when set, else REDIS_PW in medusa.cfg."""
    try:
        return site_path("redis_password_file").read_text().strip()
    except SiteValueMissing:
        medusa_cfg = site_path("medusa_cfg")
    for line in medusa_cfg.read_text(errors="replace").splitlines():
        words = line.split(None, 1)
        if len(words) == 2 and words[0] == "REDIS_PW":
            return words[1].strip()
    raise ValueError(f"no REDIS_PW in {medusa_cfg}")


def _redis_get(key: str, host: str, password: str) -> str:
    # mean/stddev are published as plain string GETs by BlockFormatBeam.cpp
    out = subprocess.run(
        ["redis-cli", "-h", host, "get", key],
        env={**os.environ, "REDISCLI_AUTH": password},
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    if out.returncode != 0:
        raise RuntimeError(f"redis-cli failed for key={key}: rc={out.returncode} stderr={out.stderr.strip()}")
    val = out.stdout.strip()
    if val == "" or val == "(nil)":
        raise RuntimeError(f"Redis key {key} is empty or missing")
    return val


def _cache_key(source: str, beam: int, pol: int) -> str:
    return f"{source}:{beam}:{pol}"


def _load_cache(path: Path) -> dict:
    try:
        with open(path, "r") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_cache(path: Path, cache: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w") as f:
            json.dump(cache, f, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except OSError as e:
        print(f"[S/N] warning: could not write cache to {path}: {e}", file=sys.stderr)


def query_live_noise_std(
    beam: int,
    source: str = "bf_proc_stat",
    pol: int = 0,
    cache_path: Path = DEFAULT_CACHE_PATH,
    cache_ttl_s: float = DEFAULT_CACHE_TTL_S,
    force_refresh: bool = False,
):
    # Returns (mean, stddev, mean_key, stddev_key, age_s); age_s=0 means fresh Redis read.
    prefix = {
        "bf_proc_stat": "Casm_bf_proc_stat",
        "beam_stat": "Casm_beam_stat",
    }[source]
    mean_key = f"{prefix}_{beam}_{pol}_mean"
    stddev_key = f"{prefix}_{beam}_{pol}_stddev"

    cache = _load_cache(cache_path) if cache_path else {}
    ckey = _cache_key(source, beam, pol)
    now = time.time()
    entry = cache.get(ckey)
    if (not force_refresh) and entry is not None:
        age = now - float(entry.get("ts", 0.0))
        if age < cache_ttl_s:
            return (float(entry["mean"]), float(entry["stddev"]), mean_key, stddev_key, age)

    host = site_value("primary_host")
    password = _redis_password()
    mean = float(_redis_get(mean_key, host, password))
    stddev = float(_redis_get(stddev_key, host, password))

    if cache_path:
        cache[ckey] = {
            "ts": now,
            "mean": mean,
            "stddev": stddev,
            "mean_key": mean_key,
            "stddev_key": stddev_key,
            "host": host,
        }
        _save_cache(cache_path, cache)

    return mean, stddev, mean_key, stddev_key, 0.0


# In-memory cache of matched-filter peak per (fwhm, nchan, dm); the
# canonical SNRCalibrator call is ~hundreds of ms, batch sweeps reuse it.
_MF_PEAK_CACHE: dict = {}


def _canonical_mf_peak(
    fwhm_samples: float,
    nchan: int,
    dm: float,
    fch1: float,
    foff: float,
    tsamp_local: float,
    nsamples: int = 32768,
):
    # Empirical mf_peak via SNRCalibrator on a noiseless dispersed-then-dedispersed pulse
    key = (
        round(fwhm_samples, 4),
        nchan,
        round(dm, 3),
        round(fch1, 6),
        round(foff, 9),
        round(tsamp_local, 12),
        nsamples,
    )
    if key in _MF_PEAK_CACHE:
        return _MF_PEAK_CACHE[key]
    from casm_offline_frb_injector.inject_frb import GaussianPulse, SNRCalibrator

    pulse = GaussianPulse(
        fwhm_samples=fwhm_samples,
        dm=dm,
        fch1=fch1,
        foff=foff,
        nchans=nchan,
        tsamp=tsamp_local,
        nsamples=nsamples,
    )
    cal = SNRCalibrator(pulse.dedisperse(), fwhm_samples, nchan)
    out = (float(cal.matched_filter_peak), float(cal.optimal_fwhm))
    _MF_PEAK_CACHE[key] = out
    return out


def matched_filter_snr(
    amp: float,
    sigma_n: float,
    pulse_sigma_ms: float,
    nchan: int = nchans,
    tsamp_s_local: float = tsamp_s,
    dm: float | None = None,
    fch1: float = fch1_MHz,
    foff: float = foff_MHz,
    method: str = "auto",
):
    # Matched-filter S/N for a per-channel Gaussian pulse of peak `amp` added
    # to nchan independent intensity channels with per-sample std `sigma_n`.
    # method="canonical" -> empirical mf_peak via SNRCalibrator (exact, matches inject_frb.py)
    # method="analytical" -> S/N = (A/sigma_n) * sqrt(N) * sqrt(sigma_t*sqrt(pi));
    #                       biases high ~30% for sigma_t < 1 samp, <4% for >= 2 samp
    # The installed injector supplies the canonical method for auto.
    sigma_t_samp = pulse_sigma_ms / (tsamp_s_local * 1000.0)
    fwhm_samples = 2.355 * sigma_t_samp  # FWHM = 2 sqrt(2 ln 2) sigma

    if method in ("auto", "canonical"):
        mf_peak, opt_fwhm = _canonical_mf_peak(
            fwhm_samples=fwhm_samples,
            nchan=nchan,
            dm=(100.0 if dm is None else dm),  # mf_peak is ~DM-independent
            fch1=fch1,
            foff=foff,
            tsamp_local=tsamp_s_local,
        )
        snr = amp * mf_peak / (sigma_n * np.sqrt(nchan))
        info = {
            "method": "canonical",
            "mf_peak": mf_peak,
            "optimal_fwhm_samp": opt_fwhm,
            "intrinsic_fwhm_samp": fwhm_samples,
            "sigma_t_samp": sigma_t_samp,
        }
        return snr, info

    snr = (amp / sigma_n) * np.sqrt(nchan) * np.sqrt(sigma_t_samp * np.sqrt(np.pi))
    info = {"method": "analytical", "sigma_t_samp": sigma_t_samp, "intrinsic_fwhm_samp": fwhm_samples}
    return snr, info


def print_snr_estimate(
    amp: float,
    pulse_sigma_ms: float,
    beam: int,
    source: str,
    cache_path: Path = DEFAULT_CACHE_PATH,
    cache_ttl_s: float = DEFAULT_CACHE_TTL_S,
    force_refresh: bool = False,
    dm: float | None = None,
    method: str = "auto",
):
    try:
        mean, sigma_n, mean_key, std_key, age = query_live_noise_std(
            beam,
            source,
            cache_path=cache_path,
            cache_ttl_s=cache_ttl_s,
            force_refresh=force_refresh,
        )
    except (OSError, subprocess.TimeoutExpired, RuntimeError, ValueError) as e:
        print(f"[S/N] WARNING: could not query live noise std from Redis: {e}", file=sys.stderr)
        return None

    snr, info = matched_filter_snr(amp, sigma_n, pulse_sigma_ms, dm=dm, method=method)
    src_tag = f"cached {age / 60:.1f} min ago" if age > 0 else "fresh from Redis"

    print("=" * 64)
    print(f"[S/N] live noise  source={source}  beam={beam}  ({src_tag})")
    print(f"[S/N]   {mean_key} = {mean:.4f}")
    print(f"[S/N]   {std_key} = {sigma_n:.4f}")
    print(
        f"[S/N] inputs  pulse_amp={amp}  pulse_sigma_ms={pulse_sigma_ms}"
        f"  sigma_t={info['sigma_t_samp']:.3f} samp"
        f"  intrinsic_fwhm={info['intrinsic_fwhm_samp']:.2f} samp"
        f"  N_chan={nchans}"
    )
    if info["method"] == "canonical":
        print(
            f"[S/N] matched-filter mf_peak={info['mf_peak']:.1f}"
            f"  optimal_fwhm_samp={info['optimal_fwhm_samp']:.2f}"
            f"  (casm_offline_frb_injector.SNRCalibrator)"
        )
    else:
        print("[S/N] matched-filter analytical (continuous-Gaussian); biases high for sigma_t < 2 samp")
    print(f"[S/N] INJECTED_SNR_ESTIMATE {snr:.3f}  method={info['method']}")
    print("=" * 64)
    return snr


def main():
    p = argparse.ArgumentParser()
    p.add_argument(
        "--DM",
        type=str,
        help="Dispersion measure of the injected pulse. Can be specified by a single value or a range of the form start:step:end",
        required=True,
    )
    p.add_argument(
        "--pulse_amp",
        type=str,
        help="Pulse amplitude. Can be specified by a single value or a range of the form start:step:end",
        required=True,
    )
    p.add_argument("--dada_nbeam", type=int, help="NBEAM value in the output .dada_cfg file", required=True)
    p.add_argument("--output", type=str, help="Output base filename", required=True)
    p.add_argument("--base_config", type=str, help="Template hella configuration", required=False)
    p.add_argument(
        "--no_noise", action="store_false", dest="with_noise", help="Do not include noise", required=False
    )
    p.add_argument(
        "--no_config",
        action="store_false",
        dest="write_configs",
        help="Do not write hella configuration files",
        required=False,
    )

    p.add_argument("--pulse_sigma_ms", type=float, help="Intrinsic Gaussian pulse sigma in milliseconds")

    p.add_argument(
        "--snr_beam",
        type=int,
        default=6,
        help="Beam ID for live noise stats (bf_proc_stat: 0..1022, beam_stat: 0..71)",
    )
    p.add_argument(
        "--snr_source",
        choices=["bf_proc_stat", "beam_stat"],
        default="bf_proc_stat",
        help="Redis stat publisher to read",
    )
    p.add_argument("--no_snr", action="store_false", dest="estimate_snr", help="Skip S/N estimation")
    p.add_argument(
        "--snr_cache_path",
        type=str,
        default=str(DEFAULT_CACHE_PATH),
        help="JSON cache for Redis noise-std lookup",
    )
    p.add_argument(
        "--snr_cache_ttl", type=float, default=DEFAULT_CACHE_TTL_S, help="Cache TTL in seconds (default 3600)"
    )
    p.add_argument("--snr_refresh", action="store_true", help="Force a fresh Redis query")
    p.add_argument(
        "--snr_method",
        choices=["auto", "canonical", "analytical"],
        default="auto",
        help="Matched-filter S/N method",
    )

    args = p.parse_args()

    for DM in parse_range_str(args.DM):
        for pulse_amp in parse_range_str(args.pulse_amp):
            fil_path = gen_filterbank(
                DM=DM,
                pulse_amp_counts=pulse_amp,
                with_noise=args.with_noise,
                pulse_sigma_ms=args.pulse_sigma_ms,
                output_fname_base=args.output,
            )

            if args.write_configs:
                with open(fil_path.with_suffix(".fil_cfg"), "w") as cfg_file:
                    make_config(
                        "FILTERBANK",
                        fil_path.absolute(),
                        fil_path.with_suffix(".fil_candidates").absolute(),
                        args.base_config,
                        cfg_file,
                        1,
                        DM,
                        pulse_amp,
                    )

                with open(fil_path.with_suffix(".dada_cfg"), "w") as cfg_file:
                    make_config(
                        "DADA",
                        "dada",
                        fil_path.with_suffix(".dada_candidates").absolute(),
                        args.base_config,
                        cfg_file,
                        args.dada_nbeam,
                        DM,
                        pulse_amp,
                    )

            if args.estimate_snr:
                print_snr_estimate(
                    amp=pulse_amp,
                    pulse_sigma_ms=args.pulse_sigma_ms,
                    beam=args.snr_beam,
                    source=args.snr_source,
                    cache_path=Path(args.snr_cache_path),
                    cache_ttl_s=args.snr_cache_ttl,
                    force_refresh=args.snr_refresh,
                    dm=float(DM),
                    method=args.snr_method,
                )


if __name__ == "__main__":
    main()
