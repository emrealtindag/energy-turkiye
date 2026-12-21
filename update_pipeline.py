import datetime
import os
from zoneinfo import ZoneInfo
from eptr2 import EPTR2
import pandas as pd

ISTANBUL_TZ = ZoneInfo("Europe/Istanbul")
KGUP_FIX_START = datetime.datetime(2026, 11, 7, 0, 0)
KGUP_SOLAR_ANOMALY_THRESHOLD = 6000.0


def parse_custom_date(tarih_val, saat_val):
    t_str = str(tarih_val).split(".")[0].strip()
    s_str = str(saat_val).strip()
    yil = int(t_str[-4:])
    ay = int(t_str[-6:-4])
    gun = int(t_str[:-6])
    saat = int(s_str.split(":")[0])
    return datetime.datetime(yil, ay, gun, saat, 0)


def fetch_rt_gen_chunked(eptr, start_dt, end_dt, chunk_days=25):
    frames = []
    cur = start_dt.date()
    end_d = end_dt.date()
    while cur <= end_d:
        chunk_end = min(cur + datetime.timedelta(days=chunk_days - 1), end_d)
        res = eptr.call(
            "rt-gen",
            start_date=cur.strftime("%Y-%m-%d"),
            end_date=chunk_end.strftime("%Y-%m-%d"),
        )
        if isinstance(res, pd.DataFrame) and not res.empty:
            frames.append(res)
        cur = chunk_end + datetime.timedelta(days=1)
    if not frames:
        return []
    combined = pd.concat(frames, ignore_index=True)
    return combined.to_dict("records")


def build_rows_from_records(records, min_dt, max_dt, col_w, col_s, inclusive_min=False):
    yeni_satirlar = []
    for row in records:
        dt_raw = row.get("date") or row.get("tarih") or row.get("time")
        if not dt_raw:
            continue
        dt_ts = pd.to_datetime(dt_raw)
        if dt_ts.tzinfo is not None:
            dt_ts = dt_ts.tz_convert(ISTANBUL_TZ).tz_localize(None)
        dt = dt_ts.to_pydatetime().replace(minute=0, second=0, microsecond=0)

        if inclusive_min:
            if dt < min_dt or dt > max_dt:
                continue
        else:
            if dt <= min_dt or dt > max_dt:
                continue

        tarih_formati = f"{dt.day}{dt.month:02d}{dt.year}"
        saat_formati = f"{dt.hour:02d}:00"

        ruzgar = float(row.get("wind") or row.get("ruzgar") or 0.0)
        gunes = float(
            row.get("sun") or row.get("solar") or row.get("gunes") or 0.0
        )
        toplam = float(row.get("total") or row.get("toplam") or 0.0)

        toplam_yenilenebilir = ruzgar + gunes
        oran = (toplam_yenilenebilir / toplam * 100) if toplam > 0 else 0.0

        yeni_satirlar.append(
            {
                "Tarih": tarih_formati,
                "Saat": saat_formati,
                "Toplam": round(toplam, 2),
                col_w: round(ruzgar, 2),
                col_s: round(gunes, 2),
                "Toplam_Yenilenebilir": round(toplam_yenilenebilir, 2),
                "Yenilenebilir_Oran": oran,
                "dt_temp": dt,
            }
        )
    return yeni_satirlar


def update_data():
    os.makedirs("data", exist_ok=True)
    csv_path = os.path.join("data", "temiz_epias_uretim.csv")
    profil_path = os.path.join("data", "saatlik_profil.csv")

    if not os.path.exists(csv_path) and os.path.exists("temiz_epias_uretim.csv"):
        csv_path = "temiz_epias_uretim.csv"
        profil_path = "saatlik_profil.csv"

    epias_eposta = os.getenv("EPIAS_USERNAME", "kaanbolek07@gmail.com")
    epias_sifre = os.getenv("EPIAS_PASSWORD", "9pADh+qn.UWk8M")

    if not os.path.exists(csv_path):
        print(f"Hata: {csv_path} bulunamadi!")
        return

    simdi = datetime.datetime.now(ISTANBUL_TZ).replace(tzinfo=None)

    df = pd.read_csv(csv_path)
    if "Ruzgar" in df.columns and "Rüzgar" in df.columns:
        df["Rüzgar"] = df["Rüzgar"].combine_first(df["Ruzgar"])
        df = df.drop(columns=["Ruzgar"])
    if "Gunes" in df.columns and "Güneş" in df.columns:
        df["Güneş"] = df["Güneş"].combine_first(df["Gunes"])
        df = df.drop(columns=["Gunes"])

    col_w = "Rüzgar" if "Rüzgar" in df.columns else "Ruzgar"
    col_s = "Güneş" if "Güneş" in df.columns else "Gunes"

    df["dt_temp"] = df.apply(
        lambda r: parse_custom_date(r["Tarih"], r["Saat"]), axis=1
    )
    df = df[df["dt_temp"] <= simdi].drop_duplicates(subset=["dt_temp"], keep="last").sort_values("dt_temp").reset_index(drop=True)

    has_kgup_anomaly = (
        (df["dt_temp"] >= KGUP_FIX_START)
        & (pd.to_numeric(df[col_s], errors="coerce") > KGUP_SOLAR_ANOMALY_THRESHOLD)
    ).any()

    son_tarih = df["dt_temp"].iloc[-1].to_pydatetime()
    needs_fetch = has_kgup_anomaly or (son_tarih < simdi - datetime.timedelta(hours=1))

    if needs_fetch:
        try:
            eptr = EPTR2(username=epias_eposta, password=epias_sifre)
            if has_kgup_anomaly:
                print("KGUP gunes anomalisi tespit edildi. 2026-11-07 sonrasi rt-gen ile yenileniyor...")
                records = fetch_rt_gen_chunked(eptr, KGUP_FIX_START, simdi)
                yeni_satirlar = build_rows_from_records(
                    records, KGUP_FIX_START, simdi, col_w, col_s, inclusive_min=True
                )
                if yeni_satirlar:
                    df_before = df[df["dt_temp"] < KGUP_FIX_START]
                    yeni_df = pd.DataFrame(yeni_satirlar)
                    df = pd.concat([df_before, yeni_df], ignore_index=True)
                    df = df.drop_duplicates(subset=["dt_temp"], keep="last").sort_values("dt_temp").reset_index(drop=True)
                    print(f"rt-gen ile {len(yeni_df)} saatlik kayit basariyla yenilendi.")
            else:
                print("EPIAS rt-gen uzerinden eksik saatler kontrol ediliyor...")
                fetch_start = son_tarih + datetime.timedelta(hours=1)
                records = fetch_rt_gen_chunked(eptr, fetch_start, simdi)
                yeni_satirlar = build_rows_from_records(
                    records, son_tarih, simdi, col_w, col_s, inclusive_min=False
                )
                if yeni_satirlar:
                    yeni_df = pd.DataFrame(yeni_satirlar)
                    df = pd.concat([df, yeni_df], ignore_index=True)
                    df = df.drop_duplicates(subset=["dt_temp"], keep="last").sort_values("dt_temp").reset_index(drop=True)
                    print(f"{len(yeni_df)} yeni saat eklendi.")
        except Exception as e:
            print(f"Veri cekme uyarisi: {e}")

    df_out = df.drop(columns=["dt_temp"])
    df_out.to_csv(csv_path, index=False)
    print(
        f"Verideki son gecerli saat: {df_out.iloc[-1]['Tarih']} {df_out.iloc[-1]['Saat']}"
    )

    if os.path.exists(profil_path):
        profil = df_out.groupby("Saat")[[col_w, col_s]].mean().reset_index()
        profil.to_csv(profil_path, index=False)
        print("saatlik_profil.csv guncellendi.")

    print("Islem tamam! Veriler su anki saate kadar guncellendi.")


if __name__ == "__main__":
    update_data()
