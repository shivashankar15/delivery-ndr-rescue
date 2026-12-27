"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Send, Loader2, ShieldAlert, Package } from "lucide-react";
import {
  fetchCustomerChatSession,
  fetchShipments,
  sendCustomerChatMessage,
  startCustomerChat,
} from "@/lib/api";
import { LanguageBadge, StatusBadge } from "@/components/StatusBadge";
import type { MessageItem } from "@/types";

export default function CustomerWebChatPage() {
  const [awbInput, setAwbInput] = useState("");
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [chatMeta, setChatMeta] = useState<{
    awb: string;
    brand: string;
    reason_code: string;
    state: string;
    language: string;
    human_takeover: boolean;
  } | null>(null);
  const [localMessages, setLocalMessages] = useState<MessageItem[]>([]);
  const [messageInput, setMessageInput] = useState("");
  const [starting, setStarting] = useState(false);
  const [sending, setSending] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const sampleShipmentsQuery = useQuery({
    queryKey: ["chat-sample-shipments"],
    queryFn: () => fetchShipments({ page: 1, per_page: 10 }),
    retry: false,
  });

  // Poll live conversation state/messages so operator replies during Human Takeover appear automatically
  const liveConvQuery = useQuery({
    queryKey: ["chat-live-conv", conversationId],
    queryFn: () => fetchCustomerChatSession(conversationId!),
    enabled: Boolean(conversationId),
    refetchInterval: 3000,
  });

  const displayMessages = liveConvQuery.data?.messages ?? localMessages;
  const currentState = liveConvQuery.data?.state ?? chatMeta?.state ?? "INITIATED";
  const currentLang = liveConvQuery.data?.detected_language ?? chatMeta?.language ?? "en";
  const isHumanTakeover =
    liveConvQuery.data?.human_takeover ?? chatMeta?.human_takeover ?? false;
  const isTerminal = currentState === "OPTED_OUT" || currentState === "CLOSED";

  async function handleStart(targetAwb: string) {
    if (!targetAwb.trim()) return;
    setErrorMsg(null);
    setStarting(true);
    try {
      const res = await startCustomerChat(targetAwb.trim());
      setConversationId(res.conversation_id);
      setChatMeta({
        awb: res.awb,
        brand: res.brand,
        reason_code: res.reason_code,
        state: res.state,
        language: res.detected_language,
        human_takeover: res.human_takeover,
      });
      setLocalMessages(res.messages);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to start chat");
    } finally {
      setStarting(false);
    }
  }

  async function handleSendMessage(e: React.FormEvent) {
    e.preventDefault();
    if (!conversationId || !messageInput.trim() || sending || isTerminal) return;
    const text = messageInput.trim();
    setMessageInput("");
    setErrorMsg(null);

    const optimistic: MessageItem = {
      id: `local-${Date.now()}`,
      sender: "CUSTOMER",
      content: text,
      language: currentLang,
      turn_index: displayMessages.length + 1,
      created_at: new Date().toISOString(),
    };
    setLocalMessages((prev) => [...prev, optimistic]);
    setSending(true);
    try {
      const res = await sendCustomerChatMessage(conversationId, text);
      setChatMeta((prev) =>
        prev
          ? {
              ...prev,
              state: res.state,
              language: res.detected_language,
              human_takeover: res.human_takeover,
            }
          : prev
      );
      if (res.replies.length > 0) {
        setLocalMessages((prev) => [...prev, ...res.replies]);
      }
      await liveConvQuery.refetch();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to send message");
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="max-w-lg mx-auto py-6 px-3">
      {!conversationId ? (
        <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
          <div>
            <h1 className="text-base font-semibold text-slate-900">
              Start Delivery Support Chat
            </h1>
            <p className="text-xs text-slate-500 mt-1">
              Enter or select an NDR shipment AWB to open a live multilingual customer chat connected to the Dellivery backend &amp; TMS.
            </p>
          </div>

          <div className="flex gap-2">
            <input
              type="text"
              placeholder="Enter AWB (e.g. DLV...)"
              value={awbInput}
              onChange={(e) => setAwbInput(e.target.value)}
              className="flex-1 rounded-lg border border-slate-200 px-3 py-2 text-xs focus:border-teal-600 focus:outline-none"
            />
            <button
              type="button"
              disabled={starting || !awbInput.trim()}
              onClick={() => handleStart(awbInput)}
              className="rounded-lg bg-teal-700 px-4 py-2 text-xs font-medium text-white hover:bg-teal-800 disabled:opacity-40"
            >
              {starting ? "Starting..." : "Start Chat"}
            </button>
          </div>

          {errorMsg && (
            <div className="rounded-md border border-rose-200 bg-rose-50 p-2.5 text-xs text-rose-700">
              {errorMsg}
            </div>
          )}

          {sampleShipmentsQuery.data && sampleShipmentsQuery.data.items.length > 0 && (
            <div className="space-y-2 pt-2 border-t border-slate-100">
              <div className="text-[11px] font-medium text-slate-500 uppercase tracking-wider">
                Available NDR Shipments
              </div>
              <div className="max-h-56 overflow-y-auto divide-y divide-slate-100 rounded-md border border-slate-200">
                {sampleShipmentsQuery.data.items.map((item) => (
                  <button
                    key={item.awb}
                    type="button"
                    onClick={() => handleStart(item.awb)}
                    className="w-full text-left px-3 py-2 hover:bg-slate-50 flex items-center justify-between text-xs"
                  >
                    <div>
                      <span className="font-mono font-medium text-slate-900">
                        {item.awb}
                      </span>
                      <span className="text-slate-500 ml-2">
                        {item.brand} &middot; {item.reason_code.replace(/_/g, " ")}
                      </span>
                    </div>
                    <span className="text-teal-700 font-medium">Open &rarr;</span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="rounded-2xl border border-slate-200 bg-white shadow-sm overflow-hidden flex flex-col h-[640px]">
          {/* WhatsApp-style Header */}
          <div className="bg-[#0B1F3A] text-white px-4 py-3 flex items-center justify-between">
            <div className="flex items-center gap-2.5">
              <div className="h-9 w-9 rounded-full bg-teal-600 flex items-center justify-center">
                <Package className="h-4 w-4 text-white" />
              </div>
              <div>
                <div className="text-sm font-semibold">
                  {chatMeta?.brand || "Dellivery"} Support
                </div>
                <div className="text-[11px] text-slate-300 font-mono">
                  {chatMeta?.awb} &middot;{" "}
                  {isHumanTakeover ? "Live Ops Agent" : "Automated Assistant"}
                </div>
              </div>
            </div>
            <button
              type="button"
              onClick={() => {
                setConversationId(null);
                setLocalMessages([]);
              }}
              className="text-[11px] text-slate-300 hover:text-white"
            >
              Switch AWB
            </button>
          </div>

          {/* Delivery Context Banner */}
          <div className="bg-slate-50 border-b border-slate-200 px-3.5 py-2 flex flex-wrap items-center justify-between gap-2 text-[11px]">
            <span className="text-slate-600">
              Issue:{" "}
              <strong className="text-slate-800">
                {chatMeta?.reason_code.replace(/_/g, " ")}
              </strong>
            </span>
            <div className="flex items-center gap-1.5">
              <LanguageBadge lang={currentLang} />
              <StatusBadge value={currentState} />
            </div>
          </div>

          {/* Chat Thread */}
          <div className="flex-1 overflow-y-auto p-3.5 space-y-2.5 bg-[#ECE5DD]/35">
            {displayMessages.map((msg) => {
              if (msg.sender === "SYSTEM") {
                return (
                  <div key={msg.id} className="flex justify-center">
                    <span className="rounded-full bg-slate-200 px-3 py-1 text-[10px] text-slate-700">
                      {msg.content}
                    </span>
                  </div>
                );
              }
              const isCustomer = msg.sender === "CUSTOMER";
              return (
                <div
                  key={msg.id}
                  className={`flex ${isCustomer ? "justify-end" : "justify-start"}`}
                >
                  <div
                    className={`max-w-[82%] rounded-xl px-3.5 py-2 text-xs shadow-sm ${
                      isCustomer
                        ? "bg-teal-700 text-white rounded-br-sm"
                        : "bg-white border border-slate-200 text-slate-900 rounded-bl-sm"
                    }`}
                  >
                    {!isCustomer && (
                      <div className="text-[10px] font-semibold text-teal-700 mb-0.5">
                        {msg.sender === "HUMAN" ? "Operations Specialist" : "Dellivery Assistant"}
                      </div>
                    )}
                    <p className="whitespace-pre-wrap leading-relaxed">{msg.content}</p>
                    <div
                      className={`text-[10px] mt-1 text-right tabular-nums ${
                        isCustomer ? "text-teal-100" : "text-slate-400"
                      }`}
                    >
                      {new Date(msg.created_at).toLocaleTimeString([], {
                        hour: "2-digit",
                        minute: "2-digit",
                      })}
                    </div>
                  </div>
                </div>
              );
            })}

            {sending && (
              <div className="flex justify-start">
                <div className="inline-flex items-center gap-1.5 rounded-xl bg-white border border-slate-200 px-3 py-2 text-xs text-slate-500">
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-teal-600" />
                  Typing...
                </div>
              </div>
            )}
          </div>

          {errorMsg && (
            <div className="bg-rose-50 border-t border-rose-200 px-3 py-1.5 text-[11px] text-rose-700">
              {errorMsg}
            </div>
          )}

          {/* Input Bar */}
          <form
            onSubmit={handleSendMessage}
            className="border-t border-slate-200 bg-white p-2.5 flex items-center gap-2"
          >
            {isTerminal ? (
              <div className="flex items-center gap-1.5 text-xs text-slate-600 px-2 py-1">
                <ShieldAlert className="h-4 w-4 text-rose-600" />
                This chat has been closed ({currentState}).
              </div>
            ) : (
              <>
                <input
                  type="text"
                  placeholder="Type your reply in English, Hindi, Hinglish, or Tamil..."
                  value={messageInput}
                  onChange={(e) => setMessageInput(e.target.value)}
                  className="flex-1 rounded-full border border-slate-200 px-4 py-2 text-xs focus:border-teal-600 focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={!messageInput.trim() || sending}
                  aria-label="Send message"
                  className="h-9 w-9 rounded-full bg-teal-700 text-white flex items-center justify-center hover:bg-teal-800 disabled:opacity-40"
                >
                  <Send className="h-4 w-4" />
                </button>
              </>
            )}
          </form>
        </div>
      )}
    </div>
  );
}
