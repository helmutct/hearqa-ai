# A TV e o telefone na rede local (ADB)

Saiu do `CLAUDE.md` da raiz em 2026-11-21: é conhecimento vivo (a TV existe),
mas não é o foco declarado — "desenvolver e testar o algoritmo de música" — e
custava 67 linhas em todo prompt. Aqui custa zero até alguém precisar.

Os dispositivos são alcançáveis desta máquina. Se uma varredura disser o
contrário, a varredura está quebrada — esse erro custou quase uma sessão em
2026-08-08.

**A TV é uma Android TV** (as armadilhas abaixo foram medidas numa Xiaomi com
Android 11 / SDK 30). **O DHCP a move em horas**, e um endereço velho falha como
`Operation timed out`, que parece TV desligada. Sempre redescubra; nunca confie
num endereço lembrado.

Nos comandos abaixo, `$SUB` é a sua sub-rede (algo como `192.168.0`) e `$TV` o
`ip:porta` que a descoberta devolveu:

```bash
export ANDROID_HOME=/opt/homebrew/share/android-commandlinetools
ADB="$ANDROID_HOME/platform-tools/adb"
SUB=192.168.0          # ajuste para a sua rede

# 1. Quem está vivo? ICMP funciona aqui; use-o, não uma varredura TCP.
for i in $(seq 1 254); do
  ( ping -c 1 -W 400 $SUB.$i >/dev/null 2>&1 && echo "$SUB.$i" ) &
done; wait

# 2. Qual deles fala ADB? `nc`, NÃO bash /dev/tcp (ver armadilhas).
for ip in <os ips vivos>; do
  echo "$ip -> $(nc -z -G 2 -w 2 $ip 5555 26101 2>&1 | grep -oE 'port [0-9]+')"
done

# 3. Conecte e confirme o que é.
TV=<ip>:5555
"$ADB" connect "$TV"
"$ADB" devices -l                       # confirme o model: aqui
"$ADB" -s "$TV" shell getprop ro.product.model
```

Instalar / atualizar um app:

```bash
"$ADB" -s "$TV" install -r <caminho>.apk       # -r = mantém dados
"$ADB" -s "$TV" shell pm list packages | grep hearqa
"$ADB" -s "$TV" shell monkey -p <pkg> \
    -c android.intent.category.LEANBACK_LAUNCHER 1      # abre
"$ADB" -s "$TV" shell screencap -p /sdcard/s.png && \
  "$ADB" -s "$TV" pull /sdcard/s.png /tmp/shot.png      # ver armadilhas: exec-out corrompe
```

Pacotes HearQA: `com.hearqa.tv`, `com.hearqa.karaoke`.

## Armadilhas que custaram uma sessão

- **`timeout` NÃO EXISTE no macOS.** Todo `timeout 2 bash -c "exec 3<>/dev/tcp/..."`
  falha com `command not found`, o `&&` engole, e a varredura imprime NADA —
  parece um negativo limpo. Use `nc -z -G <s> -w <s>`, ou instale coreutils
  (`gtimeout`).
- **"Zero portas abertas" uniforme em vários hosts é varredura quebrada, não
  rede vazia.** Confira a ferramenta contra um host que sabidamente responde.
- **Não conclua "o sandbox bloqueia a LAN".** Um ping ao gateway responde em
  ~3 ms. Um roteador que ignora :80/:443 pela LAN é normal.
- **A porta 5555 não é garantida.** Esta TV expõe ADB clássico em 5555, mas
  *Wireless debugging* (Android 11+) usa porta alta aleatória com código de
  pareamento (`adb pair <ip>:<porta> <código>` primeiro). Se 5555 estiver
  fechada, peça os valores da tela em vez de varrer 30000-50000.
- **Confira a instalação no aparelho, não no log do build.** `pm list packages`
  e `dumpsys package <pkg> | grep versionName`; depois
  `dumpsys activity activities | grep ResumedActivity` ao abrir.

**O telefone** não está no ADB e nunca foi necessário: convidados do karaokê
entram pela web em `karaoke.hearqa.com`, então um navegador no telefone é a
superfície real de teste. Se um dia precisar, a mesma varredura o encontra;
ligue *Wireless debugging* antes.

Skills relacionadas: `install-tizen-samsung-tv`, `debug-tizen-retail-tv`,
`generate-android-apk`.
