# scrumple

One check before an agent's payment, and a simulated world to test it in.

Not published yet: there is no licence. Install it from git:

    pip install "scrumple @ git+https://github.com/thedhruvhegde/scruple@site-redesign#subdirectory=engine/packaging/scrumple"

On Windows, turn on git symlinks first (`git config --global core.symlinks true`).

Then, in your project:

    scrumple trigger changed_bank_details   # see one payment stopped, in a simulation
    scrumple init                           # put the check in front of your payment tool
    scrumple test                           # twelve simulated cases against it

The full path, with the time of each step, is in `docs/pay/START.md`. `time_to_first.sh` runs it.

The check runs inside your own program. It is not a security boundary: an agent with a shell, or with the provider's key, can go round it.

There is one source tree. `src/scrumple/pay`, `world` and `connect` are links into `engine/scruple`.
