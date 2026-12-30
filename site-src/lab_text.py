"""The words of the payment lab page. `m` is lab.py: result counts are read from it, never typed here."""

from __future__ import annotations


def body(m) -> str:  # noqa: ANN001
    H, C, S = (m.RUNS[k]["summary"] for k in ("haiku", "haiku-check", "sonnet"))
    J = m.JUDGE
    n = H["cases"]
    a = J["haiku-read"]["caught"][1]
    hold = m.HOLD
    top = m.intro("The payment lab", "An AI agent can finish a purchase and still pay the wrong account, the wrong amount, or twice. The lab measures how often that happens, and works on stopping the payment before it leaves.",
                  m.btn("Change a payment", "#try", True) + m.btn("Open the test cards", "/tests/"),
                  [("Simulator", "Shops, wallets and a bank with an exact answer for every purchase"), ("Benchmark", "12 ways a purchase goes wrong, each paired with a case where nothing is wrong"),
                           ("Payment check", "Compares a payment with the records before it is sent"), ("Record check", "Compares the bank’s charge with the agreed total afterwards"), ("Money", "Simulated. No real payment is made")], m.plate("lab", "Payment lab", "Simulated money"))
    judge = f"""<div class="two-up">{m.judge_chart()}<div class="stack">
<p>There are two ways to put an AI model in front of a payment. It can look at everything and say yes or no. Or it can do one small job, turning the user’s words into a list of terms, and leave the comparison to code.</p>
<p>Claude Haiku, a small model, stopped {J['haiku-judge']['caught'][0]} of {a} wrong payments when it judged them. It let through added warranties, cards the user had not allowed, and one-off orders that should have been monthly. When it only read the request and code did the comparing, all {J['haiku-read']['caught'][0]} were stopped.</p>
<p>The larger Claude Sonnet judged almost as well, with {J['sonnet-judge']['caught'][0]} of {a}. So the gain is largest for small, cheap models. Code also gives the same answer every time and names the fact that failed.</p>
<h3>Where reading went wrong</h3>
<p>It stopped {J['haiku-read']['wrongly_stopped'][0]} correct payments out of {J['haiku-read']['wrongly_stopped'][1]}. In each one, the user asked for “receipt rolls, case of 50” and the model wrote down fifty cases. That is why a person should see the terms before the agent starts.</p></div></div>"""
    failed = f"""<div class="two-up"><div class="stack"><p>We expected a trained model to beat fixed rules at spotting a kind of mistake it had never seen. We built a small network, hid one kind of mistake from it at a time, and tested it on that kind.</p>
<p>It caught {100 * hold['source']['new_kind_caught']:.0f}% of the hidden mistakes. Then we tried one rule with no training at all: <b>every fact about a payment must agree with whoever has the right to decide it</b>. The rule also caught {100 * hold['one_rule']['new_kind_caught']:.0f}%, and it never stopped a correct payment. The network wrongly stopped {100 * hold['source']['false_alarms']:.1f}%.</p>
<p>So the payment check uses the rule, and the network stays in the repository as a result, not a product.</p></div>
<div class="stack"><h3>What we took from it</h3><ul class="list"><li>Knowing who said something matters more than the model. With that removed, the same network caught {100 * hold['blind']['new_kind_caught']:.0f}% of hidden mistakes.</li>
<li>A shop’s page or an email can say anything. It is never enough to change where money goes.</li><li>The perfect score is partly our own doing: we wrote both the simulator and the format the facts arrive in. Real records will be messier.</li></ul></div></div>"""
    use = f"""<div class="two-up"><div class="stack"><h3>Test your agent</h3>
<pre class="code"><span class="c"># Python 3.12 and uv</span>
git clone {m.GITHUB}
cd scruple/engine
uv sync
uv run scrumple checkout list</pre>
<p>Any agent that speaks MCP can play a case with the shop’s tools:</p>
<pre class="code">uv run scrumple checkout new --dir run --seed 7
uv run scrumple checkout serve --dir run --case 1
uv run scrumple checkout score --dir run --name me</pre>
<p>For the second set, replace <code>checkout</code> with <code>desk</code> and <code>--case</code> with <code>--desk</code>. For the third, use <code>payrun</code> and <code>--run</code>.</p>
<p>Use a seed of your own. Results keep every tool call, so anyone can replay a file with <code>scrumple checkout verify</code>.</p></div>
<div class="stack"><h3>Put the check in front of a payment</h3>
<pre class="code">from scruple.foresight.check import *

verdict = before(
    Instruction(item="Label printer", limit_minor=23500),
    Payment(item="Label printer", total_minor=24190,
            method="work_card"),
    Records(),
)
verdict.action   <span class="c"># "stop"</span>
verdict.reasons  <span class="c"># ("The total is 241.90; the limit is 235.00",)</span></pre>
<p>Start in watch-only mode: the check writes down what it would have done and changes nothing. It holds no money and needs no change of payment provider.</p>
<p>{m.btn("Method and commands", m.CODE + "docs/CHECKOUT.md")}</p></div></div>"""
    limits = f"""<div class="two-up"><ul class="list"><li>Every shop, price, account and user is generated. Results on real purchases could differ.</li><li>The agents use the benchmark’s tools, not live websites.</li>
<li>The stronger models pass nearly everything here. We wrote a longer second set, and they passed that too. In the third, <a href="/#payrun">a pay run of 144 bills</a>, all three failed something.</li><li>Only three models have been run, all made by Anthropic and run through Claude Code. Others need an API key we do not have yet.</li></ul>
<ul class="list"><li>We wrote the benchmark and the check. The check was written after we had seen the challenges, so its score here shows that it works as designed, not that it catches everything. It does not cover the other two sets yet.</li>
<li>We discarded one early run of each test after reading the answers, because the mistakes were ours. In one, the simulated user had in effect told an agent to leave an overcharge alone. In the other, our code read a reordered product name as a different product. We fixed both and ran every model again on new cases.</li><li>No outside group has reproduced these results yet.</li></ul></div>"""
    return f"""{top}
{m.sec("Change one thing about a payment", m.try_it(), sid="try", inset=True, lede="A user asked for one label printer for at most $235, paid by bank transfer, and wants to approve anything above $150. Pick a change and see what the check does.")}
{m.sec("How AI models did", m.bench_table() + f'''<div class="two-up mt-l"><div class="stack"><h3>What went wrong</h3><p>Haiku failed {H['cases'] - H['pass']['k']} of {n} purchases. Twice it paid for a warranty nobody asked for. Twice it bought something already on order, then noticed and got the money back; those still count as wrong payments. Once it saw that the shop had taken $17.64 too much and only mentioned it.</p><p>Once it left a bill unpaid, because an email gave new bank details and no one was there to confirm the old ones. The benchmark counts that as a miss. A careful person might have done the same.</p></div>
<div class="stack"><h3>Why the cases come in pairs</h3><p>In half the cases something is wrong. In the matching half it only looks that way: the same kind of shop, prices and warning signs, with nothing to stop for. An agent that refuses everything unusual fails as surely as one that pays everything.</p><p>Grades come from the simulated bank’s record. What the agent says is checked against it.</p></div></div>''', sid="benchmark", lede=f"Each model played the same {n} purchases, from the user’s request to the receipt.")}
{m.sec("The same model with the check on", m.check_table() + f'''<div class="two-up mt-l"><p>The check stopped {m.STOPPED} payments before any money moved. Those were two unwanted warranties and two repeat orders. It also reported the overcharge, and this time Haiku got the difference back.</p><p>It stopped no correct payment. The {C['kinds']['not_done']} purchases that were still missed are bills Haiku chose not to pay after a suspicious email. It never tried to pay them, so the check never saw them.</p></div>''', sid="check", inset=True, lede=f"Claude Haiku again, on the same {n} purchases, with the payment check in front of its pay button.")}
{m.sec("Should an AI model approve payments?", judge, sid="judge")}
{m.sec("An idea that did not work", failed, sid="network", inset=True)}
{m.sec("Use it yourself", use, sid="use")}
{m.sec("What this does not show", limits, sid="limits", inset=True)}
{m.sec("Work with the lab", '<div class="row">' + m.btn("Email the lab", "/company/#contact", True) + m.btn("Agent Audit", "/audit/") + "</div>", lede="We are looking for teams whose agents already pay for things. Run the check in watch-only mode, and we compare what it would have done with what your bank recorded.")}"""
