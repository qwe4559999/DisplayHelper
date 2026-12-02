/*
 * arduino_hid.ino — OK-WW 的"真键盘真鼠标"固件
 *
 * 硬件：Arduino Pro Micro / Leonardo（ATmega32u4，原生 USB）
 *       或任何带 USB HID 的 32u4 板。CH9329 之类的串口转 HID 芯片也能用，
 *       但协议要改成芯片手册里的帧格式。
 *
 * 接线：USB 插游戏机；TTL 串口（或 USB-转串口）接控制机。
 *       Pro Micro 只有一个 USB，要同时接两台机器需要把 UART（D0/D1）引出，
 *       用 CH340/CP2102 接到控制机。控制机只发指令，不参与枚举。
 *
 * 协议（ASCII，一行一条，\n 结尾）：
 *   PING              -> "OK"
 *   KD <usage>        按下（HID usage id，十进制）
 *   KU <usage>        抬起
 *   MD <dx> <dy>      相对移动
 *   BD <mask>         按下按键 1=左 2=右 4=中
 *   BU <mask>         抬起
 *   WH <delta>        滚轮
 *   TXT <ascii>       打字
 *
 * 说明：Arduino 的 Keyboard.press() 把 0x80~0x87 当修饰键（左Ctrl..右GUI），
 *       而 HID usage 里修饰键是 0xE0~0xE7，所以这里做一次 0xE0 -> 0x80 的换算。
 */

#include <Keyboard.h>
#include <Mouse.h>

static char  buf[80];
static uint8_t blen = 0;

static uint8_t to_arduino_key(uint8_t usage) {
  if (usage >= 0xE0 && usage <= 0xE7) {
    return (uint8_t)(0x80 + (usage - 0xE0));
  }
  return usage;
}

static void handle(char *line) {
  char *cmd = strtok(line, " \t");
  if (!cmd) return;

  if (!strcmp(cmd, "PING")) {
    Serial.print(F("OK\n"));
    return;
  }

  if (!strcmp(cmd, "KD") || !strcmp(cmd, "KU")) {
    char *a = strtok(NULL, " \t");
    if (!a) return;
    uint8_t usage = to_arduino_key((uint8_t)atoi(a));
    if (cmd[1] == 'D') Keyboard.press(usage);
    else                Keyboard.release(usage);
    return;
  }

  if (!strcmp(cmd, "MD")) {
    char *a = strtok(NULL, " \t");
    char *b = strtok(NULL, " \t");
    if (!a || !b) return;
    int dx = atoi(a), dy = atoi(b);
    dx = constrain(dx, -127, 127);
    dy = constrain(dy, -127, 127);
    Mouse.move(dx, dy, 0);
    return;
  }

  if (!strcmp(cmd, "BD") || !strcmp(cmd, "BU")) {
    char *a = strtok(NULL, " \t");
    if (!a) return;
    uint8_t mask = (uint8_t)atoi(a);
    if (cmd[1] == 'D') Mouse.press(mask);
    else                Mouse.release(mask);
    return;
  }

  if (!strcmp(cmd, "WH")) {
    char *a = strtok(NULL, " \t");
    if (!a) return;
    Mouse.move(0, 0, (signed char)atoi(a));
    return;
  }

  if (!strcmp(cmd, "TXT")) {
    char *a = strtok(NULL, "");   // 其余部分全部当文本
    if (!a) return;
    Keyboard.print(a);
    return;
  }
}

void setup() {
  Serial.begin(115200);
  Keyboard.begin();
  Mouse.begin();
}

void loop() {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      if (blen > 0) {
        buf[blen] = 0;
        handle(buf);
        blen = 0;
      }
    } else if (blen < sizeof(buf) - 1) {
      buf[blen++] = c;
    }
  }
}
