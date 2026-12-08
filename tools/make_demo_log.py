"""Make a demo log so BMS Bench can be tried without hardware.

Simulated, not recorded: two Li-ion cells, 3 h discharge, 24 min rest, CC-CV charge (6 h 42 min, 2 s samples).

    python tools/make_demo_log.py demo.log
    python -m logmon gui --replay demo.log
"""
import math, random, sys
random.seed(7)
out = open(sys.argv[1] if len(sys.argv) > 1 else "demo.log", "w")
cap = [3500.0, 3420.0]; soc = [0.97, 0.95]; temp = [24.0, 24.3]
def ocv(s):  # rough Li-ion OCV curve, mV
    return 3000 + 1200*s - 380*math.exp(-14*s) + 110*math.tanh(6*(s-0.5)) - 40*s*s
dt = 2.0; t = 0.0; seq = 0; start_h = 9*3600
phases = [("dis", 3.0*3600), ("rest", 0.4*3600), ("chg", 3.3*3600)]
for name, dur in phases:
    t_end = t + dur
    while t < t_end:
        seq += 1
        hh = start_h + t
        pref = "%02d:%02d:%06.3f -> " % (hh//3600, (hh%3600)//60, hh%60)
        up = int(t*1000) + 5000
        chg = name == "chg"
        out.write(pref + f"UART_META_V1,boot_id=demo01,seq={seq},utc_valid=0,charger_present={int(chg)},emitted_uptime_ms={up}\n")
        for b in (0, 1):
            if name == "dis":
                i = -(720 + 180*math.sin(t/900 + b) + random.gauss(0, 15))
            elif name == "rest":
                i = random.gauss(0, 0.4)
            else:
                v_now = ocv(soc[b]) + 0.06*1000*0.9
                i = 1000.0 if soc[b] < 0.80 else max(60.0, 1000.0*math.exp(-(soc[b]-0.80)*9))
                i += random.gauss(0, 6)
            soc[b] = min(1.0, max(0.0, soc[b] + i*dt/3600/cap[b]))
            r = 0.065 + 0.01*b
            v = ocv(soc[b]) + i*r + random.gauss(0, 0.8)
            if chg: v = min(v, 4200 + random.gauss(0, 0.5))
            temp[b] += (24 + abs(i)/1000*6 - temp[b])*dt/900 + random.gauss(0, 0.01)
            n = b + 1
            out.write(pref + f"UART_BAT_V1,seq={seq},id=BAT{n},available=1,valid=1,sampled_at_ms={up},vcell_mv={v:.0f},"
                      f"current_ma={i:.0f},avg_current_ma={i:.0f},soc_x100={soc[b]*10000:.0f},temp_c_x100={temp[b]*100:.0f},"
                      f"cycles_x100={1240+30*b},cycles=12,pckp_mv={v:.0f},charging={int(chg)},error=0,polls_ok={seq},polls_fail=0,"
                      f"parallel=0,heartbeat=0,allow_charge=1,block_charge=0,cross_charge_fault=0,charge_fet_forced_off=0\n")
            out.write(pref + f"UART_REG_V1,seq={seq},id=BAT{n},valid=1,status=0x0000,chgstat=0x0000,protstatus=0x0000\n")
        if seq % 30 == 0:
            out.write(pref + f"MCU_HEALTH_V1,boot_id=demo01,health_seq={seq//30},uptime_ms={up},main_progress_count={seq},main_age_ms=12,sample_age_ms=40\n")
        t += dt
print(seq, "samples")
