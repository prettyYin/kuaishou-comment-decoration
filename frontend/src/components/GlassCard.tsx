import React from "react";
import { motion, type HTMLMotionProps } from "framer-motion";

interface GlassCardProps extends HTMLMotionProps<"div"> {
  children: React.ReactNode;
  hoverable?: boolean;
  className?: string;
}

export function GlassCard({ children, hoverable = false, className = "", ...props }: GlassCardProps) {
  return (
    <motion.div
      className={`glass-panel rounded-2xl text-[var(--text-main)] ${
        hoverable ? "glass-panel-hover" : ""
      } ${className}`}
      {...props}
    >
      {children}
    </motion.div>
  );
}
