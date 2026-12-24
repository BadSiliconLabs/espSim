//! Device models that are not tied to a chip: the things a board wires to the pins, fed with
//! what the SoC model already decoded (GPIO levels, SPI bytes, RMT bit streams). A board owns
//! them and adds what is module-specific — pin numbers, the visible window of a glass, where
//! each LED of a chain sits physically.
pub mod sx1262;
pub mod battery;
pub mod bmi270;
pub mod bmm150;
pub mod co5300;
pub mod dcs_panel;
pub mod ft5x06;
pub mod touch_i2c;
pub mod hd44780;
pub mod misc;
pub mod imu_motion;
pub mod sdcard;
pub mod sensors;
pub mod serial;
pub mod i2c_chips;
pub mod meshtastic;
pub mod spi_bitbang;
pub mod ssd1306;
pub mod timed;
pub mod ws2812;

pub use battery::{Battery, Max17048I2c};
pub use bmi270::{Bmi270, BMI270_ADDRESS};
pub use bmm150::{Bmm150, Bmm150Trim};
pub use dcs_panel::DcsPanel;
pub use ft5x06::{Ft5x06, Ft5x06Points, FT5X06_ADDRESS};
pub use spi_bitbang::SpiBitBang;
pub use ws2812::Ws2812Chain;
pub use hd44780::{Hd44780, Pcf8574Lcd};
pub use ssd1306::{Oled, OledI2c, OledKind};
pub use sensors::{Bme280, Mpu6050, RegDevice, RegI2c, Tca8418, Xpt2046};
pub use timed::{Dht, Ds18b20, HcSr04};
pub use misc::{Max7219Chain, StepDir, Tm1637, Uln2003};
pub use sdcard::SdCard;
