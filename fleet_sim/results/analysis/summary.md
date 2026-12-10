# Analisi statistica delle campagne di stress test

Episodi analizzati: 3200. Generato da `analysis/analyze.py`.

## 1. Panoramica delle campagne

Esiti con intervallo di confidenza di Wilson al 95%.

| campagna | n | successo | collisione | uscita di strada | timeout |
|---|---|---|---|---|---|
| Baseline | 1000 | 50.2% [47.1, 53.3] | 34.5% [31.6, 37.5] | 14.1% [12.1, 16.4] | 1.2% [0.7, 2.1] |
| Fattoriale | 900 | 31.3% [28.4, 34.4] | 49.1% [45.9, 52.4] | 9.7% [7.9, 11.8] | 9.9% [8.1, 12.0] |
| Elementi stradali | 300 | 70.0% [64.6, 74.9] | 30.0% [25.1, 35.4] | 0.0% [0.0, 1.3] | 0.0% [0.0, 1.3] |
| Random | 600 | 36.5% [32.7, 40.4] | 48.3% [44.4, 52.3] | 8.5% [6.5, 11.0] | 6.7% [4.9, 9.0] |

## 2. Baseline e confronto con la tesi di riferimento

Successo: 50.2% [47.1, 53.3] su 1000 episodi, contro l'81,8% riportato da La Russa (1000 episodi, stessa configurazione dichiarata). Test z per due proporzioni: z = -14.9, p = 2.6e-50.

## 3. Disegno fattoriale (traffico x incidenti x passeggeri)

900 episodi: 36 combinazioni x 25 seed comuni.

### Successo per densità del traffico

| densità del traffico | n | successo | timeout |
|---|---|---|---|
| 0.05 | 225 | 73.3% [67.2, 78.7] | 2.7% [1.2, 5.7] |
| 0.15 | 225 | 34.7% [28.8, 41.1] | 1.3% [0.5, 3.8] |
| 0.25 | 225 | 14.2% [10.3, 19.4] | 8.9% [5.8, 13.3] |
| 0.35 | 225 | 3.1% [1.5, 6.3] | 26.7% [21.3, 32.8] |

### Successo per prob. di incidente

| prob. di incidente | n | successo | timeout |
|---|---|---|---|
| 0 | 300 | 35.3% [30.1, 40.9] | 7.0% [4.6, 10.5] |
| 0.1 | 300 | 32.3% [27.3, 37.8] | 9.0% [6.3, 12.8] |
| 0.2 | 300 | 26.3% [21.7, 31.6] | 13.7% [10.2, 18.0] |

### Successo per passeggeri

| passeggeri | n | successo | timeout |
|---|---|---|---|
| 0 | 300 | 32.0% [27.0, 37.5] | 8.7% [6.0, 12.4] |
| 3 | 300 | 30.3% [25.4, 35.8] | 9.7% [6.8, 13.5] |
| 6 | 300 | 31.7% [26.7, 37.1] | 11.3% [8.2, 15.4] |

### Regressione logistica del fallimento

Fallimento = qualsiasi esito diverso dal successo; errori standard clusterizzati per seed.

| termine | odds ratio | IC 95% | p |
|---|---|---|---|
| traffico (+0,1) | 4.31 | [2.87, 6.47] | 1.68e-12 |
| prob. incidente (+0,1) | 1.37 | [1.01, 1.85] | 0.0413 |
| passeggero in più | 1.00 | [0.95, 1.06] | 0.886 |

Interazione traffico x incidenti: OR = 0.96, p = 0.49.

Timeout in funzione dei passeggeri (a parità di traffico e incidenti): OR per passeggero = 1.06, p = 0.00271.

### Confronti appaiati (McNemar esatto sul successo)

| confronto | coppie | successo solo con A | successo solo con B | p |
|---|---|---|---|---|
| 0 vs 6 passeggeri | 300 | 15 | 14 | 1 |
| incidenti 0 vs 0,2 | 300 | 34 | 7 | 2.53e-05 |
| traffico 0,05 vs 0,35 | 225 | 158 | 0 | 5.47e-48 |

## 4. Elementi stradali

Mappe di quattro blocchi dello stesso tipo, 50 seed comuni, traffico 0,14.

| map | n | successo | collisione | uscita di strada | timeout |
|---|---|---|---|---|---|
| Rotonde | 50 | 42.0% [29.4, 55.8] | 58.0% [44.2, 70.6] | 0.0% [0.0, 7.1] | 0.0% [0.0, 7.1] |
| Incroci a X | 50 | 54.0% [40.4, 67.0] | 46.0% [33.0, 59.6] | 0.0% [0.0, 7.1] | 0.0% [0.0, 7.1] |
| Rampe | 50 | 68.0% [54.2, 79.2] | 32.0% [20.8, 45.8] | 0.0% [0.0, 7.1] | 0.0% [0.0, 7.1] |
| Curve | 50 | 74.0% [60.4, 84.1] | 26.0% [15.9, 39.6] | 0.0% [0.0, 7.1] | 0.0% [0.0, 7.1] |
| Incroci a T | 50 | 82.0% [69.2, 90.2] | 18.0% [9.8, 30.8] | 0.0% [0.0, 7.1] | 0.0% [0.0, 7.1] |
| Rettilinei | 50 | 100.0% [92.9, 100.0] | 0.0% [0.0, 7.1] | 0.0% [0.0, 7.1] | 0.0% [0.0, 7.1] |

Test Q di Cochran (successo uguale per tutti i tipi, dati appaiati per seed): Q = 49.9, p = 1.4e-09.

## 5. Campionamento casuale: modello del fallimento

600 scenari indipendenti (seed diversi). Regressione logistica; pseudo-R2 di McFadden = 0.167.

| termine | odds ratio | IC 95% | p |
|---|---|---|---|
| traffico (+0,1) | 3.10 | [2.43, 3.95] | 5.52e-20 |
| prob. incidente (+0,1) | 0.92 | [0.67, 1.27] | 0.614 |
| passeggero in più | 1.05 | [0.95, 1.15] | 0.333 |
| blocco di mappa in più | 1.62 | [1.37, 1.92] | 2.12e-08 |

## 6. Politiche di guida

Stessi 200 scenari della baseline (seed 10-209).

| policy | n | successo | collisione | uscita di strada | timeout |
|---|---|---|---|---|---|
| Expert (stocastica) | 200 | 49.5% [42.6, 56.4] | 37.0% [30.6, 43.9] | 13.0% [9.0, 18.4] | 0.5% [0.1, 2.8] |
| Expert (deterministica) | 200 | 46.0% [39.2, 52.9] | 39.0% [32.5, 45.9] | 14.0% [9.9, 19.5] | 1.0% [0.3, 3.6] |
| IDM (a regole) | 200 | 48.0% [41.2, 54.9] | 50.0% [43.1, 56.9] | 1.0% [0.3, 3.6] | 1.0% [0.3, 3.6] |

| confronto (McNemar) | coppie | successo solo con A | successo solo con B | p |
|---|---|---|---|---|
| Expert (stocastica) vs IDM (a regole) | 200 | 46 | 43 | 0.832 |
| Expert (stocastica) vs Expert (deterministica) | 200 | 27 | 20 | 0.382 |

## 7. Telemetria: come avvengono i fallimenti

2800 episodi delle quattro campagne valide; un campione ogni 0,5 s (383799 campioni). Metriche per episodio sugli ultimi 2 s prima della fine; per gli episodi riusciti si usa la guida tipica (mediana sull'intero episodio). `throttle_brake` > 0 = accelerazione, < 0 = frenata. La distanza minima è tra i centri dei veicoli (lo shuttle è lungo 3,6 m).

### Collisioni

Tipo del primo urto: crash_vehicle 1079, crash_object 88.

- Velocità all'impatto con un veicolo: mediana 11.2 km/h (quartili 6.5-17.5); 43% sotto 10 km/h, 19% sotto 5 km/h.
- Comando medio negli ultimi 2 s: +0.24: nell'80% degli urti lo shuttle sta ancora accelerando in media (nella guida normale degli episodi riusciti il 6% delle finestre di 2 s è in frenata).
- Distanza mediana dal veicolo più vicino: 10.4 m a 5 s dall'urto, 8.1 m a 2 s, 6.7 m a 1 s (guida tipica negli episodi riusciti: 15.1 m).
- Avanzamento sul percorso al momento dell'urto: mediana 44% (gli urti avvengono lungo tutto il percorso, non solo alla partenza).

### Uscite di strada

- Velocità negli ultimi 2 s: mediana 26.6 km/h contro 26.3 km/h di guida tipica (Mann-Whitney p = 0.026).
- Velocità di imbardata (quanto sta curvando): mediana 8.5 gradi/s contro 2.4 gradi/s (p = 3.2e-79).
- Frenata media prima dell'uscita: solo 3% degli episodi.

### Timeout

- Velocità finale mediana 0.2 km/h; 96% in frenata: lo shuttle resta fermo (bloccato dal traffico o da un ostacolo) fino allo scadere del tempo.

### Casi di studio

Scelti automaticamente come gli episodi più vicini alla mediana sulle metriche sopra.

- collisione: campagna `stress-baseline`, seed 869, run 2421.
- uscita di strada: campagna `stress-factorial-v2`, seed 27, run 4764.

## 8. Più shuttle nella stessa scena

Scenari della baseline (5 blocchi, traffico 0,14) con 1 shuttle (300 seed, 10-309), 3 shuttle (100 seed, 10-109), 5 shuttle (300 seed, 10-309) in colonna (ambiente multi-agente di MetaDrive; la condizione con 1 shuttle usa lo stesso ambiente).

### Esito di tutti gli shuttle

Gli shuttle dello stesso episodio condividono traffico e mappa, quindi non sono indipendenti: gli intervalli sono bootstrap per episodio (4000 ricampionamenti degli episodi interi).

| flotta | n | successo | collisione | uscita di strada | timeout |
|---|---|---|---|---|---|
| 1 shuttle | 300 | 47.0% [41.7, 52.7] | 40.0% [34.7, 45.7] | 11.3% [7.7, 15.0] | 1.7% [0.3, 3.3] |
| 3 shuttle | 300 | 51.3% [44.0, 58.7] | 36.7% [30.3, 43.3] | 11.0% [6.3, 16.3] | 1.0% [0.0, 2.3] |
| 5 shuttle | 1500 | 46.0% [42.1, 49.9] | 40.9% [37.3, 44.7] | 12.5% [9.4, 15.8] | 0.6% [0.1, 1.3] |

### Collisioni con un veicolo: con chi

Veicolo più vicino nel passo precedente l'urto.

| flotta | collisioni con veicoli | con un altro shuttle | con il traffico |
|---|---|---|---|
| 1 shuttle | 120 | 0 | 120 |
| 3 shuttle | 110 | 18 | 92 |
| 5 shuttle | 614 | 247 | 367 |

### Episodi in cui tutti gli shuttle arrivano

| flotta | episodi | tutti arrivati |
|---|---|---|
| 1 shuttle | 300 | 47.0% [41.4, 52.6] |
| 3 shuttle | 100 | 27.0% [19.3, 36.4] |
| 5 shuttle | 300 | 15.0% [11.4, 19.5] |

### Successo per posizione nella colonna

Shuttle 0 è l'ultimo della colonna; quello con l'indice più alto è in testa.

| flotta | shuttle | successo | collisione | urti con un altro shuttle |
|---|---|---|---|---|
| 1 shuttle | 0 | 47.0% [41.4, 52.6] | 40% | 0 |
| 3 shuttle | 0 | 62.0% [52.2, 70.9] | 20% | 3 |
| 3 shuttle | 1 | 48.0% [38.5, 57.7] | 42% | 8 |
| 3 shuttle | 2 (testa) | 44.0% [34.7, 53.8] | 48% | 7 |
| 5 shuttle | 0 | 66.3% [60.8, 71.4] | 18% | 10 |
| 5 shuttle | 1 | 53.0% [47.4, 58.6] | 33% | 52 |
| 5 shuttle | 2 | 36.0% [30.8, 41.6] | 52% | 71 |
| 5 shuttle | 3 | 38.3% [33.0, 43.9] | 52% | 71 |
| 5 shuttle | 4 (testa) | 36.3% [31.1, 41.9] | 51% | 43 |

### Shuttle 0 (stessa partenza in ogni condizione): confronto appaiato

| confronto (McNemar) | coppie | successo solo con A | successo solo con B | p |
|---|---|---|---|---|
| 1 vs 3 shuttle | 100 | 10 | 28 | 0.0051 |
| 1 vs 5 shuttle | 300 | 17 | 75 | 7.29e-10 |


### Partenze e destinazioni diverse

Stessi scenari in colonna e con partenze e destinazioni diverse: 3 shuttle su 100 seed, 5 shuttle su 300 seed. Lo shuttle 0 ha la stessa partenza e la stessa destinazione nelle due disposizioni; gli altri entrano dalle strade laterali. Intervalli bootstrap per episodio.

Esito di tutti gli shuttle:

| gruppo | n | successo | collisione | uscita di strada | timeout |
|---|---|---|---|---|---|
| 3 shuttle, colonna | 300 | 51.3% [43.7, 59.0] | 36.7% [30.0, 43.3] | 11.0% [6.3, 16.3] | 1.0% [0.0, 2.3] |
| 3 shuttle, partenze diverse | 300 | 56.3% [49.7, 63.0] | 27.0% [21.7, 32.3] | 13.0% [9.7, 16.7] | 3.7% [1.7, 6.0] |
| 5 shuttle, colonna | 1500 | 46.0% [41.9, 50.1] | 40.9% [37.3, 44.8] | 12.5% [9.4, 15.7] | 0.6% [0.1, 1.3] |
| 5 shuttle, partenze diverse | 1500 | 57.2% [54.3, 60.0] | 28.0% [25.5, 30.6] | 12.1% [10.3, 13.9] | 2.7% [1.8, 3.9] |

| flotta | disposizione | collisioni con veicoli | con un altro shuttle | episodi con tutti arrivati |
|---|---|---|---|---|
| 3 shuttle | colonna | 110 | 18 | 27.0% [19.3, 36.4] |
| 3 shuttle | partenze diverse | 81 | 13 | 26.0% [18.4, 35.4] |
| 5 shuttle | colonna | 614 | 247 | 15.0% [11.4, 19.5] |
| 5 shuttle | partenze diverse | 420 | 80 | 10.3% [7.4, 14.3] |

Shuttle 0, confronto appaiato sugli stessi seed (McNemar esatto):

| confronto | coppie | successo solo con A | successo solo con B | p |
|---|---|---|---|---|
| 3 shuttle: colonna (A) vs partenze diverse (B) | 100 | 23 | 8 | 0.0107 |
| da solo (A) vs 3 shuttle con partenze diverse (B) | 100 | 11 | 14 | 0.69 |
| 5 shuttle: colonna (A) vs partenze diverse (B) | 300 | 77 | 20 | 4.59e-09 |
| da solo (A) vs 5 shuttle con partenze diverse (B) | 300 | 32 | 33 | 1 |

## 9. Scenari generati da LLM e campionamento casuale

I 4 scenari generati da Gemini nella tesi di Terrenzi e 50 scenari estratti a caso nello stesso spazio di parametri concesso all'LLM (mappa di 4 blocchi qualsiasi, traffico 0,15-0,25, ostacoli 0-0,2, passeggeri 0-6). Ogni scenario gira sugli stessi 50 seed, orizzonte 2500.

### Replica degli scenari LLM

`strict` corrisponde all'ambiente dello script di Terrenzi (valori predefiniti di MetaDriveEnv); `legacy` è la sua classificazione (il contatto con il marciapiede conta come collisione).

| scenario | Terrenzi SR / CR / ORR / TR | reference: SR / CR / ORR / TR | strict: SR / CR / ORR / TR | strict, legacy: SR / CR |
|---|---|---|---|---|
| OXCS | 12 / 82 / 6 / 0 | 26 / 74 / 0 / 0 | 24 / 72 / 4 / 0 | 24 / 72 |
| OXCT | 14 / 78 / 8 / 0 | 26 / 74 / 0 / 0 | 26 / 70 / 4 / 0 | 26 / 70 |
| CCSS | 24 / 64 / 6 / 6 | 28 / 68 / 0 / 4 | 20 / 64 / 10 / 6 | 20 / 64 |
| TTRR | 50 / 46 / 2 / 2 | 34 / 34 / 32 / 0 | 24 / 42 / 32 / 2 | 24 / 42 |

### Gli scenari LLM nella distribuzione degli scenari casuali

Successo per scenario (50 episodi ciascuno). Scenari casuali: mediana 32%, quartili 22-50%, minimo 6%; critici (successo < 50%): 36 su 50.

| scenario LLM | successo | scenari casuali con successo minore o uguale |
|---|---|---|
| OXCS | 26.0% [15.9, 39.6] | 17 su 50 |
| OXCT | 26.0% [15.9, 39.6] | 17 su 50 |
| CCSS | 28.0% [17.5, 41.7] | 20 su 50 |
| TTRR | 34.0% [22.4, 47.8] | 31 su 50 |

Successo medio dei 4 scenari LLM: 28.5%; dei 50 scenari casuali: 36.2%. Probabilità che 4 scenari casuali (estratti dai 50) abbiano un successo medio non superiore: p = 0.224. Scenari critici: 4 su 4 per l'LLM; P(almeno 4 su 4 a caso) = 0.255.

| campione | episodi | fallimenti |
|---|---|---|
| scenari LLM | 200 | 71.5% [64.9, 77.3] |
| scenari casuali | 2500 | 63.8% [61.9, 65.7] |

### Quanto contano i parametri

Regressione logistica del fallimento sugli scenari casuali (errori standard raggruppati per scenario; pseudo-R2 di McFadden = 0.076). I blocchi sono contati rispetto al rettilineo.

| termine | odds ratio | IC 95% | p |
|---|---|---|---|
| traffico (+0,1) | 4.53 | [2.31, 8.90] | 1.16e-05 |
| prob. incidente (+0,1) | 1.03 | [0.74, 1.44] | 0.863 |
| passeggero in più | 1.01 | [0.93, 1.09] | 0.828 |
| curva (vs rettilineo) | 1.51 | [1.11, 2.03] | 0.00766 |
| incrocio a X | 1.38 | [1.02, 1.86] | 0.0372 |
| incrocio a T | 1.12 | [0.80, 1.56] | 0.502 |
| rotonda | 1.80 | [1.40, 2.31] | 3.85e-06 |
| rampa | 2.24 | [1.64, 3.04] | 2.89e-07 |

| scenario LLM | successo osservato | successo previsto dal modello |
|---|---|---|
| OXCT | 26% | 21% |
| CCSS | 28% | 40% |
| OXCS | 26% | 22% |
| TTRR | 34% | 17% |

