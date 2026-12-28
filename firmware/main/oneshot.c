// Draw ONE color picture on a PicPak from memory, then sleep. Nothing is written to the frame's storage: the program
// is loaded into RAM over USB (picpak.py), and it is built without any flash driver.
//
// The draw: the stock refresh for the four inks, then 20 short passes with pulse tables of our own (pulses_A.bin or
// pulses_B.bin). Every pulse is paired with one the other way, so that a dot's charges cancel. How such a table is laid out
// and loaded: "E-paper LUT research" by Jonas Niesner, https://github.com/jonasniesner/epaper-lut-research
//
// picpak.py fills in the dots and the pulses: it finds JOB by its magic in the built image.
#include <stdio.h>
#include <string.h>
#include "driver/gpio.h"
#include "driver/spi_master.h"
#include "esp_attr.h"
#include "esp_rom_sys.h"
#include "esp_sleep.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

// The pins of the panel (CS to SDA) and of the frame's button, as wired in the PicPak
#define CS     9
#define DC     8
#define RST    10
#define BUSY   20
#define SCK    6
#define SDA    3
#define BUTTON 2

#define DOTS  120000
#define CHUNK 3000 // bytes sent at a time, 4 dots each

typedef struct __attribute__((packed)) {
    char magic[16];
    uint8_t draw;          // 0 = only say what the panel is, do not draw
    uint8_t sleep;         // 1 = deep sleep after the draw (the button wakes the frame's own software)
    uint8_t pad[2];
    uint8_t pulses[12000]; // "PS1", 0, frame clock, number of passes; then the passes, PASS bytes each
    uint8_t dots[DOTS];    // one byte per dot: change << 6 | ink << 4 | level; the dot starts as ink ^ change
} job_t;
// A pass: 1 byte direction (0 = for dots that start white or yellow, 1 = black or red), 16 bytes that say which of the
// table's 4 pulses each level gets, the table (TABLE bytes).
#define TABLE 536
#define PASS  (1 + 16 + TABLE)
DRAM_ATTR __attribute__((used, aligned(4))) volatile job_t JOB = {.magic = "PAPERBOI-1SHOT\x01"};

// The sleep code asks the flash driver (left out of this program) which pins the flash chip is on, to leave those
// alone. ESP32-C3: GPIO12-17 (datasheet, "SPI0/1" pins). Order: clock, Q, D, CS0, HD, WP.
uint8_t esp_mspi_get_io(int io) {
    static const uint8_t DRAM_ATTR p[] = {15, 17, 16, 14, 12, 13};
    return io >= 0 && io < 6 ? p[io] : 255;
}

static spi_device_handle_t slow, fast;
static DMA_ATTR uint8_t out[CHUNK];

static void ms(int n) {
    vTaskDelay(pdMS_TO_TICKS(n));
}

static void tx(spi_device_handle_t d, const uint8_t *b, int n) {
    spi_transaction_t t = {.length = 8 * n, .tx_buffer = b};
    ESP_ERROR_CHECK(spi_device_polling_transmit(d, &t));
}

// A command and its data. The stock software sends every data byte as its own transfer, so this does too.
static void cmdn(uint8_t c, const uint8_t *d, int n) {
    static DMA_ATTR uint8_t one[4];
    one[0] = c;
    gpio_set_level(DC, 0);
    gpio_set_level(CS, 0);
    tx(slow, one, 1);
    gpio_set_level(CS, 1);
    for (int i = 0; i < n; i++) {
        one[0] = d[i];
        gpio_set_level(DC, 1);
        gpio_set_level(CS, 0);
        tx(slow, one, 1);
        gpio_set_level(CS, 1);
    }
}
#define CMD(c, ...)                                                                                          \
    do {                                                                                                     \
        const uint8_t _d[] = {__VA_ARGS__};                                                                  \
        cmdn(c, _d, sizeof _d);                                                                              \
    } while (0)

static void data(spi_device_handle_t d, const uint8_t *b, int n) {
    gpio_set_level(DC, 1);
    gpio_set_level(CS, 0);
    tx(d, b, n);
    gpio_set_level(CS, 1);
}

// Wait while the panel is busy (the pin is low). -> ms waited, -1 = it never came back
static int wait_busy(int limit_ms) {
    int64_t t = esp_timer_get_time();
    while (!gpio_get_level(BUSY)) {
        if (esp_timer_get_time() - t > 1000LL * limit_ms) return -1;
        ms(5);
    }
    return (esp_timer_get_time() - t) / 1000;
}

static void reset(void) {
    gpio_set_level(RST, 1);
    ms(20);
    gpio_set_level(RST, 0);
    ms(20);
    gpio_set_level(RST, 1);
    ms(20);
}

static void pins(void) {
    gpio_config_t o = {.pin_bit_mask = 1ULL << CS | 1ULL << DC | 1ULL << RST, .mode = GPIO_MODE_OUTPUT};
    gpio_set_level(CS, 1);
    gpio_set_level(RST, 1);
    gpio_config(&o);
    gpio_set_level(CS, 1);
    gpio_set_level(DC, 0);
    gpio_set_level(RST, 1);
    gpio_config_t i = {.pin_bit_mask = 1ULL << BUSY, .mode = GPIO_MODE_INPUT};
    gpio_config(&i);
}

// Ask the panel for its ID (command 0x70). By hand, before the SPI block takes the pins: the panel answers on the data
// line itself.
static void read_id(uint8_t *id) {
    gpio_config_t o = {.pin_bit_mask = 1ULL << SCK | 1ULL << SDA, .mode = GPIO_MODE_OUTPUT};
    gpio_set_level(SCK, 0);
    gpio_config(&o);
    gpio_set_level(DC, 0);
    gpio_set_level(CS, 0);
    for (int b = 7; b >= 0; b--) {
        gpio_set_level(SDA, 0x70 >> b & 1);
        esp_rom_delay_us(1);
        gpio_set_level(SCK, 1);
        esp_rom_delay_us(1);
        gpio_set_level(SCK, 0);
    }
    gpio_set_level(CS, 1);
    gpio_set_direction(SDA, GPIO_MODE_INPUT);
    gpio_set_level(DC, 1);
    gpio_set_level(CS, 0);
    esp_rom_delay_us(2);
    for (int i = 0; i < 3; i++) {
        int v = 0;
        for (int b = 0; b < 8; b++) {
            gpio_set_level(SCK, 1);
            esp_rom_delay_us(2);
            v = v << 1 | gpio_get_level(SDA);
            gpio_set_level(SCK, 0);
            esp_rom_delay_us(2);
        }
        id[i] = v;
    }
    gpio_set_level(CS, 1);
}

static void spi_up(void) {
    spi_bus_config_t b = {.mosi_io_num = SDA,
                          .miso_io_num = -1,
                          .sclk_io_num = SCK,
                          .quadwp_io_num = -1,
                          .quadhd_io_num = -1,
                          .max_transfer_sz = 4096};
    ESP_ERROR_CHECK(spi_bus_initialize(SPI2_HOST, &b, SPI_DMA_CH_AUTO));
    spi_device_interface_config_t d = {
        .clock_speed_hz = 1000000, .mode = 0, .spics_io_num = -1, .queue_size = 1};
    ESP_ERROR_CHECK(spi_bus_add_device(SPI2_HOST, &d, &slow));
    d.clock_speed_hz = 4000000; // pixel codes only
    ESP_ERROR_CHECK(spi_bus_add_device(SPI2_HOST, &d, &fast));
}

// The stock software's own setup
static void init_default(void) {
    reset();
    wait_busy(5000);
    CMD(0x00, 0x07, 0x29);
    CMD(0x01, 0x07, 0x00);
    CMD(0x03, 0x10, 0x54, 0x44);
    CMD(0x06, 0xC0, 0xC0, 0xC0);
    CMD(0x30, 0x08);
    CMD(0x41, 0x00);
    CMD(0x50, 0x37);
    CMD(0x61, 0x01, 0x90, 0x01, 0x2C);
    CMD(0x65, 0x00, 0x00, 0x00, 0x00);
    CMD(0xE3, 0x22);
    CMD(0xE7, 0x1C);
    CMD(0xE9, 0x01);
    CMD(0xFF, 0xA5);
    CMD(0xEF, 0x01, 0x32, 0x08, 0x32, 0x0A, 0x32, 0x0F, 0x19);
    CMD(0xFD, 0x01);
    CMD(0xE8, 0x00);
    CMD(0xDF, 0x3C);
    CMD(0xDC, 0x00);
    CMD(0xDD, 0x01);
    CMD(0xDE, 0x14);
    CMD(0xFF, 0xE3);
}

// Power on, draw, power off, controller asleep. -> ms the draw took, -1 = stuck
static int refresh(void) {
    CMD(0x04);
    ms(20);
    int a = wait_busy(50000);
    CMD(0x12, 0x00);
    ms(20);
    int b = wait_busy(50000);
    CMD(0x02, 0x00);
    ms(20);
    int c = wait_busy(50000);
    CMD(0x07, 0xA5);
    return a < 0 || b < 0 || c < 0 ? -1 : b;
}

// Send 2 bits per dot. pass = NULL: the ink the dot starts from. Else: which of the pass's pulses the dot gets.
static void send_dots(const uint8_t *pass) {
    const uint8_t *dots = (const uint8_t *)JOB.dots;
    CMD(0x10);
    for (int i = 0; i < DOTS; i += 4 * CHUNK) {
        for (int k = 0; k < CHUNK; k++) {
            int four = 0;
            for (int j = 0; j < 4; j++) {
                uint8_t d = dots[i + 4 * k + j];
                int ink = d >> 4 & 3, change = d >> 6, level = d & 15, v;
                if (pass) {
                    int direction = ink == 0 || ink == 3;
                    v = direction == pass[0] ? pass[1 + level] & 3 : 0;
                } else {
                    v = ink ^ change;
                }
                four = four << 2 | v;
            }
            out[k] = four;
        }
        data(fast, out, CHUNK);
    }
}

static void finish(int nap) {
    fflush(stdout);
    ms(500);
    if (nap) {
        esp_deep_sleep_enable_gpio_wakeup(1ULL << BUTTON, ESP_GPIO_WAKEUP_GPIO_LOW);
        esp_deep_sleep_start();
    }
    while (1) ms(1000);
}

void app_main(void) {
    const uint8_t *pulses = (const uint8_t *)JOB.pulses;
    const int passes = pulses[5];
    uint8_t id[3];
    int64_t start = esp_timer_get_time();

    ms(300);
    pins();
    reset();
    wait_busy(5000);
    read_id(id);
    printf("1SHOT panel %02x %02x %02x\n", id[0], id[1], id[2]);
    if (id[0] != 6 || id[1] != 1 || id[2] != 1) {
        printf("1SHOT STOP unknown panel, nothing drawn\n");
        finish(0);
    }
    spi_up();
    if (!JOB.draw) {
        CMD(0x07, 0xA5);
        printf("1SHOT DONE check only, nothing drawn\n");
        finish(0);
    }
    if (memcmp(pulses, "PS1", 4) || passes > (int)(sizeof JOB.pulses - 6) / PASS) {
        CMD(0x07, 0xA5);
        printf("1SHOT STOP bad pulse tables, nothing drawn\n");
        finish(0);
    }

    init_default();
    send_dots(NULL);
    int took = refresh();
    printf("1SHOT base %d ms\n", took);

    const uint8_t *pass = pulses + 6;
    for (int n = 0; n < passes && took >= 0; n++, pass += PASS) {
        init_default();
        CMD(0x00, 0x07, 0xA9); // use our table, not the panel's own
        CMD(0x30, pulses[4]);  // frame clock
        CMD(0x01, 0x07, 0x00, 0x2C, 0x14, 0x78, 0x2C);
        send_dots(pass);
        memcpy(out, pass + 17, TABLE);
        CMD(0x20);
        data(slow, out, TABLE);
        took = refresh();
        printf("1SHOT pass %d of %d: %d ms\n", n + 1, passes, took);
    }
    if (took < 0) {
        printf("1SHOT STOP the panel stopped answering\n");
        finish(0);
    }
    printf("1SHOT DONE in %d s%s\n", (int)((esp_timer_get_time() - start) / 1000000), JOB.sleep ? ", sleeping" : "");
    finish(JOB.sleep);
}
