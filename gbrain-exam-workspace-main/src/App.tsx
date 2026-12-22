import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { AuthProvider } from './lib/auth';
import { ToastProvider } from './components/ui';
import { AdminOnly, Layout } from './components/Layout';
import Login from './pages/Login';
import Dashboard from './pages/Dashboard';
import Templates from './pages/Templates';
import TemplateEditor from './pages/TemplateEditor';
import Exams from './pages/Exams';
import Results from './pages/Results';
import Organization from './pages/Organization';
import Settings from './pages/Settings';
import MyExams from './pages/MyExams';
import MyAnalysis from './pages/MyAnalysis';
import Attempt from './pages/Attempt';
export default function App() {
  return <BrowserRouter><ToastProvider><AuthProvider><Routes><Route path="/" element={<Login/>}/><Route path="/login" element={<Login/>}/><Route element={<Layout/>}><Route path="/my-exams" element={<MyExams/>}/><Route path="/my-analysis" element={<MyAnalysis/>}/><Route path="/attempts/:id" element={<Attempt/>}/><Route element={<AdminOnly/>}><Route path="/dashboard" element={<Dashboard/>}/><Route path="/templates" element={<Templates/>}/><Route path="/templates/new" element={<TemplateEditor key="new"/>}/><Route path="/templates/:id" element={<TemplateEditor/>}/><Route path="/exams" element={<Exams/>}/><Route path="/results" element={<Results/>}/><Route path="/organization" element={<Organization/>}/><Route path="/settings" element={<Settings/>}/></Route><Route path="*" element={<Navigate to="/" replace/>}/></Route></Routes></AuthProvider></ToastProvider></BrowserRouter>;
}
