// Compatibility shim for Boost >= 1.87, which removed the legacy io_service API from <boost/asio.hpp>.
// Found first via -isystem, then forwards to the real header.
#ifndef TAILOR_COMPAT_BOOST_ASIO_HPP
#define TAILOR_COMPAT_BOOST_ASIO_HPP

#include_next <boost/asio.hpp>
#include <boost/asio/deadline_timer.hpp>
#include <boost/asio/executor_work_guard.hpp>
#include <boost/asio/post.hpp>
#include <boost/asio/dispatch.hpp>
#include <boost/date_time/posix_time/posix_time_types.hpp>

namespace boost
{
namespace asio
{
class io_service : public io_context
{
public:
  io_service() = default;
  explicit io_service(int concurrency_hint) : io_context(concurrency_hint) {}

  class work
  {
  public:
    explicit work(io_service& s) : guard_(s.get_executor()) {}
    work(const work& o) : guard_(o.guard_) {}
  private:
    executor_work_guard<io_context::executor_type> guard_;
  };

  void reset() { restart(); }

  template <typename F>
  void post(F&& f) { boost::asio::post(*this, std::forward<F>(f)); }

  template <typename F>
  void dispatch(F&& f) { boost::asio::dispatch(*this, std::forward<F>(f)); }
};
}  // namespace asio
}  // namespace boost

#endif  // TAILOR_COMPAT_BOOST_ASIO_HPP
