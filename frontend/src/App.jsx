import React, { useEffect, useState } from "react";
import { BookOpen, Brain, CalendarDays, ChartNoAxesCombined, FileUp, GraduationCap, LogOut, MessageCircle, RefreshCw, Sparkles, Trash2 } from "lucide-react";

const API = "http://127.0.0.1:8000";
const card = "bg-white border border-slate-200 rounded-2xl shadow-sm";
async function request(path, options={}) {
  const res = await fetch(API + path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || "Something went wrong");
  return data;
}
function App() {
  const [user, setUser] = useState(() => { try { return JSON.parse(localStorage.getItem("gf_user")); } catch { return null; } });
  const [page, setPage] = useState("dashboard");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [docs, setDocs] = useState([]);
  const [stats, setStats] = useState([]);
  const [dashboard, setDashboard] = useState({});
  const [selectedTopic, setSelectedTopic] = useState(null);
  const [questions, setQuestions] = useState([]);
  const [quizId, setQuizId] = useState(null);
  const [questionIndex, setQuestionIndex] = useState(0);
  const [answers, setAnswers] = useState({});
  const [quizResult, setQuizResult] = useState(null);
  const [plan, setPlan] = useState([]);
  const [examDate, setExamDate] = useState("");
  const [hours, setHours] = useState(2);
  const [chatQuestion, setChatQuestion] = useState("");
  const [chatAnswer, setChatAnswer] = useState(null);
  const [deleteTarget, setDeleteTarget] = useState(null);

  const refresh = async () => {
    if (!user) return;
    const [d, s, p] = await Promise.all([
      request(`/api/documents/${user.id}`), request(`/api/dashboard/${user.id}`), request(`/api/plan/${user.id}`)
    ]);
    setDocs(d); setDashboard(s); setStats(s.topic_stats || []); setPlan(p.plan || []);
  };
  useEffect(() => { refresh().catch(e => setError(e.message)); }, [user?.id]);

  const run = async (fn) => {
    setBusy(true); setError(""); setMessage("");
    try { await fn(); } catch (e) { setError(e.message); } finally { setBusy(false); }
  };
  const login = async (email, password, isRegister=false, name="Student") => run(async () => {
    const data = await request(isRegister ? "/api/register" : "/api/login", {
      method: "POST", headers: {"Content-Type":"application/json"},
      body: JSON.stringify(isRegister ? {name,email,password} : {email,password})
    });
    setUser(data); localStorage.setItem("gf_user", JSON.stringify(data)); setPage("dashboard");
  });
  const logout = () => { localStorage.removeItem("gf_user"); setUser(null); setPage("dashboard"); };

  if (!user) return <Login onLogin={login} busy={busy} error={error} />;
  const nav = [
    ["dashboard","Dashboard",ChartNoAxesCombined],["upload","Upload files",FileUp],
    ["gaps","Knowledge gaps",Brain],["plan","Revision plan",CalendarDays],["tutor","AI tutor",MessageCircle]
  ];
  const upload = async (file, type) => run(async () => {
    const form = new FormData(); form.append("user_id", user.id); form.append("doc_type", type); form.append("file", file);
    const result = await request("/api/upload", {method:"POST", body:form});
    setMessage(`Uploaded ${result.filename} — ${result.pages} page(s), ${result.chunks} text chunks.`);
    await refresh();
  });
  const deleteDocument = () => {
    if (!deleteTarget) return;
    const target = deleteTarget;
    return run(async () => {
      await request(`/api/documents/${target.id}?user_id=${user.id}`, {method:"DELETE"});
      setDocs(current => current.filter(doc => doc.id !== target.id));
      setDeleteTarget(null);
      setMessage("Document deleted successfully.");
      refresh().catch(e => setError(e.message));
    });
  };
  const analyse = () => run(async () => {
    const result = await request(`/api/analyse/${user.id}`, {method:"POST"});
    setStats(result.topics); setMessage(`Analysis complete. Found ${result.count} topics.`); await refresh();
  });
  const startQuiz = (topic) => run(async () => {
    const data = await request(`/api/quiz/${user.id}/${topic.id}`);
    setSelectedTopic(topic); setQuizId(data.quiz_id); setQuestions(data.questions); setAnswers({}); setQuestionIndex(0); setQuizResult(null); setPage("quiz");
  });
  const submitQuiz = () => {
    if (questions.some((_, i) => !answers[i])) {
      setError("Answer every question before submitting.");
      return;
    }
    if (!window.confirm("Submit your answers and save this quiz result?")) return;
    return run(async () => {
    const result = await request("/api/quiz/submit", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({
      quiz_id:quizId, answers:questions.map((_,i)=>answers[i])
    })});
    setQuizResult(result); setStats(result.gaps); await refresh();
    });
  };
  const makePlan = () => run(async () => {
    const result = await request("/api/plan", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({user_id:user.id, exam_date:examDate, hours_per_day:Number(hours)})});
    setPlan(result.plan); setMessage(result.message);
  });
  const askTutor = () => run(async () => {
    const result = await request("/api/chat", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({user_id:user.id, question:chatQuestion})});
    setChatAnswer(result);
  });

  return <div className="min-h-screen">
    <header className="bg-slate-950 text-white">
      <div className="max-w-7xl mx-auto px-5 py-4 flex items-center justify-between">
        <div className="flex items-center gap-3"><div className="bg-indigo-500 p-2 rounded-xl"><Brain size={22}/></div><div><div className="font-bold text-lg">GapFinder AI</div><div className="text-xs text-slate-400">Find what you don't know</div></div></div>
        <div className="flex items-center gap-3 text-sm"><span className="hidden sm:block text-slate-300">{user.name}</span><button onClick={logout} className="flex items-center gap-2 bg-slate-800 hover:bg-slate-700 px-3 py-2 rounded-lg"><LogOut size={16}/> Sign out</button></div>
      </div>
    </header>
    <div className="max-w-7xl mx-auto px-4 py-6 grid md:grid-cols-[220px_1fr] gap-6">
      <aside className={`${card} p-3 h-fit`}>
        <div className="text-xs uppercase tracking-wider text-slate-400 px-3 py-2">Workspace</div>
        {nav.map(([id,label,Icon])=><button key={id} onClick={()=>setPage(id)} className={`w-full flex items-center gap-3 px-3 py-3 rounded-xl text-sm mb-1 ${page===id?"bg-indigo-50 text-indigo-700 font-semibold":"text-slate-600 hover:bg-slate-50"}`}><Icon size={18}/>{label}</button>)}
      </aside>
      <main className="min-w-0 space-y-5">
        {error && <div className="bg-red-50 border border-red-200 text-red-700 p-3 rounded-xl text-sm">{error}</div>}
        {message && <div className="bg-emerald-50 border border-emerald-200 text-emerald-700 p-3 rounded-xl text-sm">{message}</div>}
        {busy && <div className="text-sm text-indigo-600 flex items-center gap-2"><RefreshCw size={15} className="animate-spin"/> Working…</div>}
        {page==="dashboard" && <Dashboard data={dashboard} stats={stats} docs={docs} onQuiz={startQuiz} onDelete={setDeleteTarget} />}
        {page==="upload" && <Upload docs={docs} onUpload={upload} onAnalyse={analyse} busy={busy} onDelete={setDeleteTarget}/>}
        {page==="gaps" && <Gaps stats={stats} onQuiz={startQuiz}/>}
        {page==="quiz" && <Quiz topic={selectedTopic} questions={questions} answers={answers} setAnswers={setAnswers} questionIndex={questionIndex} setQuestionIndex={setQuestionIndex} result={quizResult} onSubmit={submitQuiz} busy={busy} onRetest={()=>selectedTopic && startQuiz(selectedTopic)}/>}
        {page==="plan" && <Plan plan={plan} examDate={examDate} setExamDate={setExamDate} hours={hours} setHours={setHours} onGenerate={makePlan}/>}
        {page==="tutor" && <Tutor question={chatQuestion} setQuestion={setChatQuestion} answer={chatAnswer} onAsk={askTutor}/>}
      </main>
    </div>
    {deleteTarget&&<div className="fixed inset-0 z-50 grid place-items-center bg-slate-950/50 p-4" role="presentation">
      <section role="dialog" aria-modal="true" aria-labelledby="delete-document-title" className="w-full max-w-md rounded-2xl bg-white p-6 shadow-2xl">
        <h2 id="delete-document-title" className="text-lg font-bold">Delete document?</h2>
        <p className="mt-3 text-sm text-slate-600">Are you sure you want to delete this document? This action cannot be undone.</p>
        <p className="mt-2 break-all text-sm font-medium">{deleteTarget.filename}</p>
        <div className="mt-6 flex justify-end gap-3">
          <button type="button" disabled={busy} onClick={()=>setDeleteTarget(null)} className="secondary">Cancel</button>
          <button type="button" disabled={busy} onClick={deleteDocument} className="inline-flex items-center gap-2 rounded-xl bg-rose-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-rose-700 disabled:cursor-not-allowed disabled:opacity-50"><Trash2 size={16}/> Delete</button>
        </div>
      </section>
    </div>}
    <footer className="text-center text-xs text-slate-400 py-5">GapFinder AI · Hackathon MVP · Verify extracted topics and exam frequency before relying on them.</footer>
  </div>;
}

function Login({onLogin,busy,error}) {
  const [email,setEmail]=useState("student@demo.com"), [password,setPassword]=useState("demo123"), [name,setName]=useState(""), [register,setRegister]=useState(false);
  return <div className="min-h-screen flex items-center justify-center p-5 bg-gradient-to-br from-slate-950 via-indigo-950 to-slate-900">
    <div className="w-full max-w-md bg-white rounded-3xl p-8 shadow-2xl">
      <div className="w-12 h-12 bg-indigo-600 text-white rounded-2xl grid place-items-center mb-5"><Brain/></div>
      <h1 className="text-2xl font-bold">GapFinder AI</h1><p className="text-slate-500 mt-1 mb-6">Discover your learning gaps. Study smarter.</p>
      {error && <p className="text-red-600 text-sm mb-3">{error}</p>}
      <form onSubmit={e=>{e.preventDefault();onLogin(email,password,register,name||"Student");}}>
      {register && <label className="block text-sm mb-3">Name<input required maxLength={120} className="field mt-1" value={name} onChange={e=>setName(e.target.value)} placeholder="Your name"/></label>}
      <label className="block text-sm mb-3">Email<input required type="email" maxLength={255} className="field mt-1" value={email} onChange={e=>setEmail(e.target.value)}/></label>
      <label className="block text-sm mb-5">Password<input required minLength={register?8:1} maxLength={256} className="field mt-1" type="password" value={password} onChange={e=>setPassword(e.target.value)}/>{register&&<span className="text-xs text-slate-500">Use at least 8 characters.</span>}</label>
      <button type="submit" disabled={busy} className="primary w-full">{busy?"Please wait…":register?"Create account":"Sign in"}</button>
      </form>
      <button onClick={()=>setRegister(!register)} className="w-full text-sm text-indigo-700 mt-4">{register?"Already have an account? Sign in":"Create a new student account"}</button>
      {!register && <p className="text-xs text-slate-400 mt-5 text-center">Demo: student@demo.com / demo123</p>}
    </div>
  </div>;
}

function Section({title,subtitle,children,action}) { return <section className={`${card} p-5 md:p-6`}><div className="flex flex-wrap items-start justify-between gap-3 mb-5"><div><h2 className="font-bold text-xl">{title}</h2>{subtitle&&<p className="text-sm text-slate-500 mt-1">{subtitle}</p>}</div>{action}</div>{children}</section>; }
function Dashboard({data,stats,docs,onQuiz,onDelete}) {
  const tiles=[["Topics identified",data.topics||0,"text-indigo-600"],["Quiz attempts",data.attempts||0,"text-sky-600"],["Weak topics",data.weak||0,"text-rose-600"],["Average accuracy",data.average_accuracy==null?"—":`${data.average_accuracy}%`,"text-emerald-600"]];
  return <><div><h1 className="text-2xl font-bold">Your learning dashboard</h1><p className="text-slate-500 mt-1">A clear view of what you know and what needs attention.</p></div>
    <div className="grid sm:grid-cols-2 xl:grid-cols-4 gap-3">{tiles.map(([l,v,c])=><div className={`${card} p-5`} key={l}><div className="text-sm text-slate-500">{l}</div><div className={`text-3xl font-bold mt-2 ${c}`}>{v}</div></div>)}</div>
    <Section title="Topic mastery" subtitle="Take a diagnostic quiz to build your knowledge profile.">
      {stats.length? <div className="space-y-3">{stats.slice(0,8).map(t=><TopicRow key={t.id} topic={t} onQuiz={onQuiz}/>)}</div>:<Empty text="No topics yet. Upload your syllabus and click Analyse syllabus & papers."/>}
    </Section>
    <Section title="Uploaded documents" subtitle={`${docs.length} document(s) in your workspace`}>
      <DocumentsList docs={docs} onDelete={onDelete} compact/>
    </Section>
  </>;
}
function Upload({docs,onUpload,onAnalyse,busy,onDelete}) {
  const [type,setType]=useState("Study Material"), [file,setFile]=useState(null);
  return <><div><h1 className="text-2xl font-bold">Upload learning materials</h1><p className="text-slate-500 mt-1">Keep syllabus, study notes and previous papers in separate categories.</p></div>
    <Section title="Add a document" subtitle="PDF, TXT, JPG, JPEG, and PNG supported · maximum 20 MB">
      <label className="block text-sm font-medium mb-2">Document category<select className="field mt-1" value={type} onChange={e=>setType(e.target.value)}><option>Syllabus</option><option>Study Material</option><option>Past Papers</option></select></label>
      <label className="block text-sm font-medium mb-2">Choose file<input className="field mt-1" type="file" accept=".pdf,.txt,.jpg,.jpeg,.png" onChange={e=>setFile(e.target.files[0])}/></label>
      <button disabled={!file||busy} onClick={()=>onUpload(file,type)} className="primary mt-2"><FileUp size={17}/> Upload document</button>
    </Section>
    <Section title="Your documents" action={<button onClick={onAnalyse} className="primary"><Sparkles size={16}/> Analyse syllabus & papers</button>}>
      <DocumentsList docs={docs} onDelete={onDelete}/>
    </Section>
  </>;
}
function DocumentsList({docs,onDelete,compact=false}) {
  if(!docs.length)return <Empty text={compact?"No documents uploaded yet.":"Upload your syllabus first, then add notes and past papers."}/>;
  return <div className={compact?"space-y-2":"space-y-3"}>{docs.map(doc=><div key={doc.id} className="flex items-center gap-3 rounded-xl bg-slate-50 p-3">
    <BookOpen className="shrink-0 text-indigo-600"/>
    <div className="min-w-0 flex-1">
      <div className="truncate text-sm font-medium">{doc.filename}</div>
      <div className="text-xs text-slate-500">{doc.doc_type}{doc.pages!=null?` · ${doc.pages} page(s)`:""}</div>
      {doc.uploaded_at&&<div className="text-xs text-slate-400">Uploaded {new Date(doc.uploaded_at).toLocaleString()}</div>}
    </div>
    <button type="button" onClick={()=>onDelete(doc)} aria-label={`Delete ${doc.filename}`} title="Delete document" className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-rose-200 px-2.5 py-2 text-xs font-semibold text-rose-700 transition hover:bg-rose-50 focus:outline-none focus:ring-2 focus:ring-rose-300">
      <Trash2 size={16}/><span className="hidden sm:inline">Delete</span>
    </button>
  </div>)}</div>;
}
function TopicRow({topic,onQuiz}) {
  const evaluated=topic.attempted;
  const color=topic.status==="Strong"?"bg-emerald-500":topic.status==="Medium"?"bg-amber-500":topic.status==="Weak"?"bg-rose-500":"bg-slate-300";
  const statusColor=topic.status==="Strong"?"bg-emerald-50 text-emerald-700":topic.status==="Medium"?"bg-amber-50 text-amber-700":topic.status==="Weak"?"bg-rose-50 text-rose-700":"bg-slate-100 text-slate-600";
  return <div className="border border-slate-100 rounded-xl p-3"><div className="flex flex-wrap items-center gap-2 justify-between"><div className="font-semibold">{topic.name}</div><div className="flex items-center gap-2"><span className={`text-xs px-2 py-1 rounded-full ${statusColor}`}>{topic.status}</span><button onClick={()=>onQuiz(topic)} className="text-xs text-indigo-700 font-semibold">Take quiz →</button></div></div><div className="flex items-center gap-3 mt-3"><div className="flex-1 h-2 rounded-full bg-slate-100 overflow-hidden"><div className={`h-full ${color}`} style={{width:`${evaluated?topic.accuracy:0}%`}}/></div><span className="text-xs text-slate-500 w-24 text-right">{evaluated?`${topic.accuracy}% score`:"Not evaluated"}</span></div><div className="grid sm:grid-cols-2 gap-1 text-xs text-slate-500 mt-3"><span>Knowledge gap: {evaluated?`${topic.knowledge_gap}%`:"Not evaluated"}</span><span>Past-paper frequency: {topic.exam_frequency==null?"Unavailable":`${topic.exam_frequency} paper(s)`}</span><span>Exam importance: {topic.exam_importance==null?"Unavailable":`${topic.exam_importance}% (estimated)`}</span><span>Priority score: {topic.priority==null?"Unavailable":`${topic.priority}/100`}</span></div>{topic.improvement!=null&&<div className={`text-xs mt-2 ${topic.improvement>0?"text-emerald-700":topic.improvement<0?"text-rose-700":"text-slate-500"}`}>Change from previous quiz: {topic.improvement>0?"+":""}{topic.improvement} percentage points</div>}{topic.source_documents?.length>0&&<div className="text-xs text-slate-400 mt-2">Syllabus sources: {topic.source_documents.join(", ")}</div>}</div>;
}
function Gaps({stats,onQuiz}) {
  return <><div><h1 className="text-2xl font-bold">Knowledge gap report</h1><p className="text-slate-500 mt-1">Weak topics receive higher priority, especially when they appear in past papers.</p></div>
    <Section title="Your topic analysis">{stats.length?<div className="space-y-3">{stats.map(t=><TopicRow key={t.id} topic={t} onQuiz={onQuiz}/>)}</div>:<Empty text="Analyse your syllabus first to identify topics."/>}</Section>
    <div className="text-xs text-slate-500">Classification: Weak &lt; 50% · Medium 50–79% · Strong ≥ 80%. Topics without a quiz result are Not Evaluated.</div>
  </>;
}
function Quiz({topic,questions,answers,setAnswers,questionIndex,setQuestionIndex,result,onSubmit,busy,onRetest}) {
  if(!topic)return <Empty text="Choose a topic from the dashboard or Knowledge gaps."/>;
  const question=questions[questionIndex];
  const allAnswered=questions.length>0&&questions.every((_,i)=>answers[i]);
  return <><div><h1 className="text-2xl font-bold">Diagnostic quiz</h1><p className="text-slate-500 mt-1">{topic.name}</p></div>
    <Section title={`Test: ${topic.name}`} subtitle="Answer one question at a time. Your progress is saved as you move through the quiz.">
      {!result&&question&&<><div className="flex justify-between text-sm text-slate-500"><span>Question {questionIndex+1} of {questions.length}</span><span>{Math.round((questionIndex+1)/questions.length*100)}% viewed</span></div><div className="h-2 bg-slate-100 rounded-full mt-2 mb-5"><div className="h-full bg-indigo-600 rounded-full" style={{width:`${(questionIndex+1)/questions.length*100}%`}}/></div><div className="font-semibold mb-3">{questionIndex+1}. {question.question}</div><div className="grid sm:grid-cols-2 gap-2">{question.options.map((opt,j)=>{const letter=String.fromCharCode(65+j);return <label key={j} className={`p-3 rounded-xl border text-sm cursor-pointer ${answers[questionIndex]===letter?"border-indigo-500 bg-indigo-50":"border-slate-200 hover:bg-slate-50"}`}><input type="radio" className="mr-2" name={`q${questionIndex}`} checked={answers[questionIndex]===letter} onChange={()=>setAnswers(a=>({...a,[questionIndex]:letter}))}/>{opt}</label>})}</div>{question.sources?.length>0&&<div className="text-xs text-slate-400 mt-2">Sources: {question.sources.join(", ")}</div>}<div className="flex flex-wrap gap-2 mt-5"><button disabled={questionIndex===0} onClick={()=>setQuestionIndex(i=>i-1)} className="secondary">Previous</button>{questionIndex<questions.length-1?<button disabled={!answers[questionIndex]} onClick={()=>setQuestionIndex(i=>i+1)} className="primary">Next question</button>:<button disabled={!allAnswered||busy} onClick={onSubmit} className="primary">Submit answers</button>}</div>{!answers[questionIndex]&&<p className="text-sm text-amber-700 mt-3">Select an answer before continuing.</p>}</>}
      {result&&<div className="mt-5 bg-indigo-50 p-4 rounded-xl"><div className="text-xl font-bold text-indigo-800">Score: {result.correct}/{result.total} ({result.accuracy}%)</div><div className="space-y-3 mt-4">{result.feedback.map((f,i)=><div className="text-sm" key={i}><b>{i+1}. {f.correct?"Correct":"Incorrect"}</b><p className="text-slate-600">{f.feedback}</p></div>)}</div><button onClick={onRetest} className="primary mt-4">Retake quiz</button></div>}
    </Section>
  </>;
}
function Plan({plan,examDate,setExamDate,hours,setHours,onGenerate}) {
  return <><div><h1 className="text-2xl font-bold">Adaptive revision plan</h1><p className="text-slate-500 mt-1">The plan gives more attention to weak and unattempted topics.</p></div>
    <Section title="Plan settings"><div className="grid sm:grid-cols-2 gap-4"><label className="text-sm">Exam date<input className="field mt-1" type="date" value={examDate} onChange={e=>setExamDate(e.target.value)}/></label><label className="text-sm">Available study hours per day<input className="field mt-1" type="number" min="0.5" max="16" step="0.5" value={hours} onChange={e=>setHours(e.target.value)}/></label></div><button onClick={onGenerate} disabled={!examDate} className="primary mt-4"><CalendarDays size={16}/> Generate / update plan</button></Section>
    <Section title="Your study schedule" subtitle="Generate the plan again after a retest to adapt it to your latest scores.">{plan.length?<div className="space-y-3">{plan.map(p=><div key={p.day} className="flex gap-4 p-3 rounded-xl bg-slate-50"><div className="bg-indigo-100 text-indigo-700 rounded-xl p-3 text-center min-w-16"><div className="text-xs">DAY</div><div className="font-bold text-xl">{p.day}</div></div><div className="flex-1"><div className="font-semibold">{p.topic}</div><div className="text-xs text-slate-500">{p.date} · {p.hours} hour(s) · {p.focus}</div><p className="text-sm mt-1 text-slate-600">{p.task}</p></div></div>)}</div>:<Empty text="Choose your exam date and generate your revision plan."/>}</Section>
  </>;
}
function Tutor({question,setQuestion,answer,onAsk}) {
  return <><div><h1 className="text-2xl font-bold">Grounded AI tutor</h1><p className="text-slate-500 mt-1">Ask questions based on your uploaded Study Material.</p></div>
    <Section title="Ask your study tutor"><textarea className="field min-h-28" placeholder="Example: Explain the operation of a telephone subset in simple English…" value={question} onChange={e=>setQuestion(e.target.value)}/><button disabled={!question.trim()} onClick={onAsk} className="primary mt-3"><MessageCircle size={16}/> Ask question</button>{answer&&<div className="mt-5 bg-slate-50 rounded-xl p-4"><div className="font-semibold mb-2">Answer</div><p className="whitespace-pre-wrap text-sm leading-6">{answer.answer}</p>{answer.sources?.length>0&&<div className="text-xs text-slate-500 mt-4">Retrieved sources: {answer.sources.join(" · ")}</div>}</div>}</Section>
  </>;
}
function Empty({text}) { return <div className="text-center py-10 text-slate-400 text-sm">{text}</div>; }
export default App;
