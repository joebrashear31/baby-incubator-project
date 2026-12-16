// Minimal host-side Arduino stand-in for running the sketch logic in tests.
#pragma once
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <math.h>
#include <string>
#include <type_traits>

using std::isfinite;
using std::isnan;

class __FlashStringHelper;
#define F(literal) (reinterpret_cast<const __FlashStringHelper *>(literal))
#define HIGH 1
#define LOW 0
#define OUTPUT 1
#define DEC 10
#define HEX 16

inline unsigned long g_millis = 0;
inline int g_pinValue[32] = {};
inline unsigned long millis() { return g_millis; }
inline void pinMode(uint8_t, uint8_t) {}
inline void digitalWrite(uint8_t pin, uint8_t value) { g_pinValue[pin] = value ? 255 : 0; }
inline void analogWrite(uint8_t pin, int value) { g_pinValue[pin] = value; }

template <class A, class B> std::common_type_t<A, B> min(A a, B b) { return a < b ? a : b; }
template <class A, class B> std::common_type_t<A, B> max(A a, B b) { return a < b ? b : a; }
template <class V, class L, class H> V constrain(V v, L lo, H hi) {
  return v < lo ? static_cast<V>(lo) : v > hi ? static_cast<V>(hi) : v;
}

class MockSerial {
 public:
  std::string out;
  std::deque<char> in;
  void begin(unsigned long) {}
  int available() { return static_cast<int>(in.size()); }
  int read() { const char c = in.front(); in.pop_front(); return c; }
  void send(const std::string &line) { for (char c : line) in.push_back(c); in.push_back('\n'); }

  void print(const __FlashStringHelper *s) { out += reinterpret_cast<const char *>(s); }
  void print(const char *s) { out += s; }
  void print(char c) { out += c; }
  void print(long v, int base = DEC) { fmt(base == HEX ? "%lX" : "%ld", v); }
  void print(unsigned long v, int base = DEC) { fmt(base == HEX ? "%lX" : "%lu", v); }
  void print(int v, int base = DEC) { print(static_cast<long>(v), base); }
  void print(unsigned v, int base = DEC) { print(static_cast<unsigned long>(v), base); }
  void print(unsigned char v, int base = DEC) { print(static_cast<unsigned long>(v), base); }
  void print(double v, int digits = 2) {
    if (std::isnan(v)) { out += "nan"; return; }
    char buf[48]; snprintf(buf, sizeof buf, "%.*f", digits, v); out += buf;
  }
  template <class T> void println(T v) { print(v); out += "\r\n"; }
  template <class T> void println(T v, int arg) { print(v, arg); out += "\r\n"; }
  void println() { out += "\r\n"; }

 private:
  template <class T> void fmt(const char *f, T v) { char b[32]; snprintf(b, sizeof b, f, v); out += b; }
};
inline MockSerial Serial;
